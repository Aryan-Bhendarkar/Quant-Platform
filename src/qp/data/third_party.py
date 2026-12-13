"""Third-party copies of NSE bhavcopy history, used as data only (ADR 0014).

TejHQ (Hugging Face `tejhq/indian-markets`, `nse/` raw tree) supplies 2010-01-04 onward;
NSEDATA4ME (GitHub `ancap97/NSEDATA4ME`, `data` branch) supplies 2005-01-03 to 2009-12-31. We
download plain files pinned to one revision, check their hashes, keep them unchanged under
`raw/third_party/<source>/<revision>/` with a manifest, and read them with Polars. Neither
project's code is imported or run.

Stored rows are never overwritten. On a day held from an official bhavcopy nothing is added;
the third-party rows are compared with it and differences reported (and `problems` fails the
command). On a day held from a third-party copy, only rows whose key is missing are added, e.g.
symbols an earlier revision lacked. Where both sources cover a day (2010 onward), only TejHQ is
stored and NSEDATA4ME is compared with it.
"""

import hashlib
import io
import json
import os
import re
import shutil
import urllib.request
import zipfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, ClassVar, Protocol

import polars as pl

from qp.data.bhavcopy import SCHEMA, BhavcopyError, check_rows
from qp.data.bhavcopy import SOURCE as OFFICIAL
from qp.data.calendar import CLOSE_KNOWN_AT, IST
from qp.data.store import KEY, PRICE_TOLERANCE, VOLUME_TOLERANCE, read_year, write_year

TEJHQ = "tejhq"
NSEDATA4ME = "nsedata4me"
TEJHQ_API = "https://huggingface.co/api/datasets/tejhq/indian-markets"
TEJHQ_FILES = "https://huggingface.co/datasets/tejhq/indian-markets/resolve"
NSEDATA4ME_BRANCH_API = "https://api.github.com/repos/ancap97/NSEDATA4ME/branches/data"
NSEDATA4ME_ZIP = "https://codeload.github.com/ancap97/NSEDATA4ME/zip/{revision}"

TEJHQ_START = date(2010, 1, 4)
NSEDATA4ME_START = date(2005, 1, 3)
NSEDATA4ME_END = date(2009, 12, 31)
SERIES = ("EQ", "BE", "BZ")  # ETFs trade as EQ; BE/BZ (trade-for-trade) kept, flagged by series
FLAGGED_SERIES = ("BE", "BZ")
MAX_SAMPLES = 20
STAGING_CHUNK = 250  # NSEDATA4ME member files per staged Parquet file (bounds memory)
TIMEOUT_SECONDS = 120
# Limits against a replaced or hostile archive (real data: zip 404 MB, largest member 0.3 MB,
# members 439 MB in all, compression ratio at most 3.8)
MAX_DOWNLOAD_BYTES = 2 << 30
MAX_MEMBER_BYTES = 64 << 20
MAX_ARCHIVE_BYTES = 4 << 30
MAX_COMPRESSION_RATIO = 100

REVISION = re.compile(r"[0-9a-f]{40}")
TEJHQ_PATH = re.compile(r"nse/year=(\d{4})/nse_\1\.parquet")
STORE_MEMBER = re.compile(r"[^/]+/data/store/[^/]+\.parquet")
# 16:30 IST on the session date, expressed as an offset from midnight UTC
CLOSE_OFFSET = datetime.combine(date(2000, 1, 1), CLOSE_KNOWN_AT, IST).astimezone(UTC) - datetime(
    2000, 1, 1, tzinfo=UTC
)
NSEDATA4ME_COLUMNS = [
    "date", "symbol", "series", "isin", "open", "high", "low", "close", "prev_close", "volume",
    "turnover", "trades",
]  # fmt: skip
PRICE_COLUMNS = ["open", "high", "low", "close"]


class ThirdPartyError(Exception):
    """A download or import was refused; nothing was stored."""


class Transport(Protocol):
    def get_json(self, url: str) -> Any: ...

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        """Write the body to `destination`; return its SHA-256 (hex) and size in bytes."""
        ...


class UrllibTransport:
    """Plain HTTPS GETs. Sends no credentials and no personal details."""

    headers: ClassVar[dict[str, str]] = {"User-Agent": "qp-data/1.0"}
    # Subclasses may set an opener to change how requests are made, e.g. to refuse redirects
    # (`qp.data.nse_web`). None means plain `urlopen`.
    opener: ClassVar[urllib.request.OpenerDirector | None] = None

    def _request(self, url: str) -> urllib.request.Request:
        if not url.startswith("https://"):
            raise ThirdPartyError(f"refusing a non-HTTPS URL: {url}")
        return urllib.request.Request(url, headers=self.headers)  # noqa: S310 (https only)

    def _open(self, url: str) -> Any:
        request = self._request(url)
        if self.opener is not None:
            return self.opener.open(request, timeout=TIMEOUT_SECONDS)
        return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)  # noqa: S310 (https only)

    def get_json(self, url: str) -> Any:
        with self._open(url) as response:
            return json.load(response)

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        digest, size = hashlib.sha256(), 0
        with (
            self._open(url) as response,
            destination.open("wb") as out,
        ):
            while chunk := response.read(1 << 20):
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise ThirdPartyError(f"{url}: larger than {MAX_DOWNLOAD_BYTES} bytes")
                digest.update(chunk)
                out.write(chunk)
        return digest.hexdigest(), size


# --- downloads ---------------------------------------------------------------------------------


def _folder(data_dir: Path, source: str, revision: str) -> Path:
    if not REVISION.fullmatch(revision):
        raise ThirdPartyError(f"{source}: unexpected revision id {revision!r}")
    return data_dir / "raw" / "third_party" / source / revision


def _fetch(transport: Transport, url: str, target: Path) -> tuple[str, int]:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    try:
        digest, size = transport.download(url, partial)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return digest, size


def _write_manifest(folder: Path, manifest: dict[str, Any]) -> None:
    temporary = folder / "manifest.json.tmp"
    temporary.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    os.replace(temporary, folder / "manifest.json")


def download_tejhq(data_dir: Path, transport: Transport, *, now: datetime) -> Path:
    """Download TejHQ's raw NSE yearly files at the current revision. Each file's SHA-256 must
    equal the one Hugging Face publishes for it. A complete download is not repeated."""
    revision = str(transport.get_json(f"{TEJHQ_API}/revision/main")["sha"])
    folder = _folder(data_dir, TEJHQ, revision)
    if (folder / "manifest.json").exists():
        return folder
    listing = transport.get_json(f"{TEJHQ_API}/tree/{revision}/nse?recursive=true")
    wanted = [
        e for e in listing if e.get("type") == "file" and TEJHQ_PATH.fullmatch(e.get("path", ""))
    ]
    if not wanted:
        raise ThirdPartyError(f"tejhq {revision}: no yearly price files listed")
    files = []
    for entry in sorted(wanted, key=lambda e: str(e["path"])):
        path = str(entry["path"])
        expected = entry.get("lfs") or {}
        url = f"{TEJHQ_FILES}/{revision}/{path}"
        target = folder / path
        digest, size = _fetch(transport, url, target)
        partial = target.with_name(target.name + ".part")
        if digest != expected.get("oid") or size != expected.get("size"):
            partial.unlink(missing_ok=True)
            raise ThirdPartyError(f"tejhq {path}: SHA-256 or size differs from the published one")
        os.replace(partial, target)
        files.append({"path": path, "url": url, "sha256": digest, "size": size})
    _write_manifest(
        folder,
        {
            "source": TEJHQ,
            "repository": "huggingface.co/datasets/tejhq/indian-markets",
            "revision": revision,
            "retrieved_at": now.isoformat(),
            "files": files,
        },
    )
    return folder


def download_nsedata4me(data_dir: Path, transport: Transport, *, now: datetime) -> Path:
    """Download the NSEDATA4ME `data` branch as one zip at the current commit, unchanged.
    GitHub publishes no hash for it: the manifest records ours."""
    revision = str(transport.get_json(NSEDATA4ME_BRANCH_API)["commit"]["sha"])
    folder = _folder(data_dir, NSEDATA4ME, revision)
    if (folder / "manifest.json").exists():
        return folder
    url = NSEDATA4ME_ZIP.format(revision=revision)
    name = f"NSEDATA4ME-{revision}.zip"
    target = folder / name
    digest, size = _fetch(transport, url, target)
    partial = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(partial) as archive:
            if not _price_members(archive):  # size limits first, then the CRC check
                raise ThirdPartyError(f"nsedata4me {revision}: no price files in the zip")
            if archive.testzip() is not None:
                raise ThirdPartyError(f"nsedata4me {revision}: the zip is corrupt")
    except (zipfile.BadZipFile, ThirdPartyError):
        partial.unlink(missing_ok=True)
        raise
    os.replace(partial, target)
    _write_manifest(
        folder,
        {
            "source": NSEDATA4ME,
            "repository": "github.com/ancap97/NSEDATA4ME (branch data)",
            "revision": revision,
            "retrieved_at": now.isoformat(),
            "files": [{"path": name, "url": url, "sha256": digest, "size": size}],
        },
    )
    return folder


def latest_download(data_dir: Path, source: str) -> tuple[Path, dict[str, Any]]:
    """The most recently retrieved complete download of `source`, checked against its manifest."""
    manifests = []
    for path in (data_dir / "raw" / "third_party" / source).glob("*/manifest.json"):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifests.append((str(manifest["retrieved_at"]), path.parent, manifest))
    if not manifests:
        raise ThirdPartyError(f"no {source} download: run `qp data history download` first")
    _, folder, manifest = max(manifests, key=lambda m: m[0])
    for entry in manifest["files"]:
        file = folder / entry["path"]
        digest = hashlib.sha256()
        with file.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        if digest.hexdigest() != entry["sha256"]:
            raise ThirdPartyError(f"{source} {entry['path']}: changed since download")
    return folder, manifest


# --- normalising -------------------------------------------------------------------------------


def _as_of() -> pl.Expr:
    return (pl.col("date").cast(pl.Datetime("us")) + CLOSE_OFFSET).dt.replace_time_zone("UTC")


def _to_schema(frame: pl.LazyFrame | pl.DataFrame, source: str) -> pl.LazyFrame:
    lazy = frame.lazy()
    names = lazy.collect_schema().names()
    return lazy.filter(pl.col("series").is_in(SERIES)).select(
        *(
            (pl.col(name) if name in names else pl.lit(None)).cast(dtype).alias(name)
            for name, dtype in SCHEMA.items()
            if name not in ("as_of", "source")
        ),
        _as_of().cast(SCHEMA["as_of"]).alias("as_of"),
        pl.lit(source).alias("source"),
    )


def normalise_tejhq(frame: pl.DataFrame) -> pl.DataFrame:
    return _to_schema(frame, TEJHQ).filter(pl.col("date") >= TEJHQ_START).collect()


def normalise_nsedata4me(frame: pl.DataFrame) -> pl.DataFrame:
    if not frame.filter(pl.col("date").dt.time() != pl.time(0)).is_empty():
        raise ThirdPartyError("nsedata4me: a session date carries a time of day")
    return _to_schema(frame.with_columns(pl.col("date").dt.date()), NSEDATA4ME).collect()


def _price_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The per-stock price files, refused whole if any is implausibly large or compressed."""
    members = sorted(
        (i for i in archive.infolist() if STORE_MEMBER.fullmatch(i.filename)),
        key=lambda i: i.filename,
    )
    total = 0
    for info in members:
        total += info.file_size
        if info.file_size > MAX_MEMBER_BYTES:
            raise ThirdPartyError(f"nsedata4me {info.filename}: member too large")
        if info.file_size > MAX_COMPRESSION_RATIO * max(info.compress_size, 1):
            raise ThirdPartyError(f"nsedata4me {info.filename}: implausible compression ratio")
    if total > MAX_ARCHIVE_BYTES:
        raise ThirdPartyError("nsedata4me: archive expands beyond the size limit")
    return members


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Read at most the limit, whatever size the member declares."""
    with archive.open(info) as handle:
        data = handle.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise ThirdPartyError(f"nsedata4me {info.filename}: member too large")
    return data


def _stage_nsedata4me(archive_path: Path, staging: Path) -> pl.LazyFrame:
    """Normalise every per-stock file in the zip into a few staged Parquet files, without
    extracting the zip, so memory stays bounded."""
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    def chunks(archive: zipfile.ZipFile) -> Iterator[list[pl.DataFrame]]:
        members = _price_members(archive)
        for start in range(0, len(members), STAGING_CHUNK):
            frames = []
            for info in members[start : start + STAGING_CHUNK]:
                try:
                    raw = pl.read_parquet(
                        io.BytesIO(_read_member(archive, info)), columns=NSEDATA4ME_COLUMNS
                    )
                except pl.exceptions.PolarsError as error:
                    name = info.filename
                    raise ThirdPartyError(f"nsedata4me {name}: unreadable ({error})") from error
                frames.append(normalise_nsedata4me(raw))
            yield frames

    with zipfile.ZipFile(archive_path) as archive:
        for number, frames in enumerate(chunks(archive)):
            pl.concat(frames).write_parquet(staging / f"chunk-{number:04d}.parquet")
    return pl.scan_parquet(staging / "*.parquet", hive_partitioning=False)


# --- comparing ---------------------------------------------------------------------------------


def compare(left: pl.DataFrame, right: pl.DataFrame) -> dict[str, Any]:
    """Row-by-row comparison on (date, symbol, series): counts and a few examples."""
    columns = [*PRICE_COLUMNS, "volume"]
    joined = left.select(*KEY, *columns).join(
        right.select(*KEY, *columns), on=KEY, how="full", coalesce=True, suffix="_right"
    )
    both = joined.filter(pl.col("close").is_not_null() & pl.col("close_right").is_not_null())
    price_off = pl.any_horizontal(
        (pl.col(c) - pl.col(f"{c}_right")).abs() > PRICE_TOLERANCE for c in PRICE_COLUMNS
    )
    volume_off = (pl.col("volume") - pl.col("volume_right")).abs() > VOLUME_TOLERANCE
    differing = both.filter(price_off | volume_off).sort(KEY)
    samples = differing.head(MAX_SAMPLES).with_columns(pl.col("date").cast(pl.String))
    return {
        "rows_left": left.height,
        "rows_right": right.height,
        "eq_left": left.filter(pl.col("series") == "EQ").height,
        "eq_right": right.filter(pl.col("series") == "EQ").height,
        "matched": both.height,
        "only_left": joined.filter(pl.col("close_right").is_null()).height,
        "only_right": joined.filter(pl.col("close").is_null()).height,
        "price_mismatches": both.filter(price_off).height,
        "volume_mismatches": both.filter(volume_off).height,
        "samples": samples.to_dicts(),
    }


# --- importing ---------------------------------------------------------------------------------


def import_history(data_dir: Path, *, now: datetime) -> dict[str, Any]:
    """Add the latest downloads to `prices_daily`. Every year is checked before any is written:
    one bad row refuses the whole import. Returns the report (see `write_report`)."""
    tej_folder, tej_manifest = latest_download(data_dir, TEJHQ)
    n4me_folder, n4me_manifest = latest_download(data_dir, NSEDATA4ME)
    tej_years: dict[int, Path] = {}
    for item in tej_manifest["files"]:
        if match := TEJHQ_PATH.fullmatch(item["path"]):
            tej_years[int(match[1])] = tej_folder / item["path"]
    archive = n4me_folder / n4me_manifest["files"][0]["path"]
    staging = data_dir / "tmp" / f"nsedata4me-{n4me_manifest['revision']}"
    known = pl.col("as_of") <= now

    try:
        n4me = _stage_nsedata4me(archive, staging).filter(known)

        def candidates(year: int) -> pl.DataFrame:
            if year <= NSEDATA4ME_END.year:
                return n4me.filter(
                    pl.col("date").is_between(NSEDATA4ME_START, NSEDATA4ME_END)
                    & (pl.col("date").dt.year() == year)
                ).collect()
            frame = normalise_tejhq(pl.read_parquet(tej_years[year], hive_partitioning=False))
            return frame.filter(known)

        years = sorted({*range(NSEDATA4ME_START.year, NSEDATA4ME_END.year + 1), *tej_years})
        for year in years:  # check everything before writing anything
            try:
                check_rows(candidates(year), f"{year}")
            except BhavcopyError as error:
                raise ThirdPartyError(str(error)) from error

        report: dict[str, Any] = {
            "generated_at": now.isoformat(),
            "sources": {
                TEJHQ: {k: tej_manifest[k] for k in ("revision", "retrieved_at")},
                NSEDATA4ME: {k: n4me_manifest[k] for k in ("revision", "retrieved_at")},
            },
            "years": {},
        }
        for year in years:
            new = candidates(year)
            stored = read_year(data_dir, year)
            official_days = stored.filter(pl.col("source") == OFFICIAL)["date"].unique().to_list()
            on_stored_days = pl.col("date").is_in(stored["date"].unique().to_list())
            fresh = new.filter(~pl.col("date").is_in(official_days)).join(
                stored.select(KEY), on=KEY, how="anti"
            )
            entry: dict[str, Any] = {
                "source": NSEDATA4ME if year <= NSEDATA4ME_END.year else TEJHQ,
                "rows": new.height,
                "flagged_rows": new.filter(pl.col("series").is_in(FLAGGED_SERIES)).height,
                "added": fresh.height,
                "against_stored": None,
                "tejhq_vs_nsedata4me": None,
            }
            overlap = new.filter(on_stored_days).join(fresh.select(KEY), on=KEY, how="anti")
            if not overlap.is_empty():
                days = overlap["date"].unique().to_list()
                entry["against_stored"] = compare(
                    stored.filter(pl.col("date").is_in(days)), overlap
                )
            if year >= TEJHQ_START.year:
                other = n4me.filter(
                    (pl.col("date").dt.year() == year) & (pl.col("date") >= TEJHQ_START)
                ).collect()
                if not other.is_empty():
                    entry["tejhq_vs_nsedata4me"] = compare(new, other)
            if not fresh.is_empty():
                write_year(data_dir, year, pl.concat([stored, fresh]))
            report["years"][str(year)] = entry
        return report
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def write_report(data_dir: Path, report: dict[str, Any], now: datetime) -> Path:
    folder = data_dir / "checks" / "third_party"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"import-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    os.replace(temporary, target)
    return target


def problems(report: dict[str, Any]) -> list[str]:
    """Years whose new rows disagree with rows already stored: the import must not pass."""
    found = []
    for year, entry in report["years"].items():
        check = entry["against_stored"]
        if check and (check["price_mismatches"] or check["volume_mismatches"]):
            found.append(
                f"{year}: {check['price_mismatches']} price and {check['volume_mismatches']} "
                "volume differences against stored rows (stored rows kept)"
            )
    return found


def summary(report: dict[str, Any]) -> list[str]:
    """One line per year, for the command line."""
    lines = []
    for year, entry in report["years"].items():
        line = f"{year} {entry['source']}: {entry['rows']} rows, {entry['added']} added"
        if check := entry["against_stored"]:
            line += (
                f"; vs stored: {check['matched']} matched, {check['price_mismatches']} price and "
                f"{check['volume_mismatches']} volume differences, EQ {check['eq_left']} stored "
                f"/ {check['eq_right']} new"
            )
        if check := entry["tejhq_vs_nsedata4me"]:
            line += (
                f"; vs nsedata4me: {check['matched']} matched, {check['price_mismatches']} price"
                f" / {check['volume_mismatches']} volume differences, {check['only_left']} only"
                f" tejhq, {check['only_right']} only nsedata4me"
            )
        lines.append(line)
    return lines
