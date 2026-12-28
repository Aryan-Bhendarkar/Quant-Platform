"""Point-in-time index membership (P0-06; reduced scope per ADR 0014 section 7).

Source: the `marketcalls/india-index-pit-universe` dataset (MIT, data only, 2015 onward), an
independent reconstruction from NSE Indices press releases and archived constituent lists. We
never import or run its code. Files are downloaded from GitHub pinned to one commit, checked
against git's own blob hashes, kept unchanged under `raw/third_party/marketcalls/<commit>/` with
a manifest, and turned into one table:

    universe_membership(index, symbol, from_date, to_date, ...)

`from_date` is the first session date the stock is a member (the change's effective date, which
is never earlier than the announcement). `to_date` is the first date it is NOT a member; null
means still a member. Symbols are the tickers traded on those dates, matching `prices_daily`.
Removed and delisted names stay in the table with their real exit date (survivorship).

`universe(index, day)` answers only from spells whose `from_date <= day`. It refuses days outside
the dataset's coverage and indices it does not hold (Nifty 200 is not in this dataset): it never
returns a plausible-looking answer for a date it cannot know.

It also refuses days on or after `holdout.start` in `config/validation.yaml` (CLAUDE.md rule 5:
research never loads data from the locked holdout). Live and paper trading legitimately need
today's membership, and so does building this table, so there is a way through — but it has to be
asked for: `universe(..., allow_holdout=True)`. Pass it only from `pipelines/` or from
`qp.validation.holdout.open_once()`, never from research, feature or strategy code, and `grep`
for it when you want to know who does. `load_membership` and `members_on` are the uncapped
primitives underneath, in the same way `qp.data.store.scan_prices` is uncapped for ingestion.

This is a cross-check for the liquidity universe of P0-15 and for the index-replication test of
P0-08, not the backtest universe itself.
"""

import hashlib
import json
import os
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from qp.data.third_party import (
    ThirdPartyError,
    Transport,
    _fetch,
    _folder,
    _write_manifest,
    latest_download,
)
from qp.validation import guard

SOURCE = "marketcalls"
REPOSITORY = "github.com/marketcalls/india-index-pit-universe"
COMMIT_API = "https://api.github.com/repos/marketcalls/india-index-pit-universe/commits/main"
TREE_API = (
    "https://api.github.com/repos/marketcalls/india-index-pit-universe/git/trees/"
    "{revision}?recursive=1"
)
RAW_URL = "https://raw.githubusercontent.com/marketcalls/india-index-pit-universe/{revision}/{path}"

# Our index name -> (the dataset's key, nominal size). Nifty 200 is not in the dataset.
INDICES: dict[str, tuple[str, int]] = {
    "NIFTY_50": ("NIFTY50", 50),
    "NIFTY_NEXT_50": ("NIFTYNEXT50", 50),
    "NIFTY_100": ("NIFTY100", 100),
    "NIFTY_500": ("NIFTY500", 500),
}
DOWNLOAD_PATHS = [
    "LICENSE",
    "build_report.json",
    "symbol_renames.csv",
    *(f"broad/{kind}/{key}.csv" for key, _ in INDICES.values() for kind in
      ("intervals", "snapshots", "changes")),
]  # fmt: skip
DUMMY_PREFIX = "DUMMY"  # zero-price demerger placeholders (not tradable)
TABLE_NAME = "universe_membership.parquet"
COVERAGE_NAME = "universe_membership.json"
MAX_FILE_BYTES = 64 << 20
# CLAUDE.md rule 5. Read, never written, from here: config/ is in the protected zone.
VALIDATION_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"


class UniverseError(Exception):
    """A download, build or lookup was refused; nothing was stored or returned."""


def table_dir(data_dir: Path) -> Path:
    return data_dir / "reference"


# --- download ----------------------------------------------------------------------------------


def _git_blob_sha1(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 (git's own id)


def download_membership(
    data_dir: Path, transport: Transport, *, now: datetime, paths: Iterable[str] | None = None
) -> Path:
    """Download the dataset's data files at the current commit. Each file's git blob hash must
    equal the one GitHub publishes for that commit; our SHA-256 goes in the manifest. A complete
    download of a commit is not repeated."""
    wanted = list(paths if paths is not None else DOWNLOAD_PATHS)
    try:
        revision = str(transport.get_json(COMMIT_API)["sha"])
        folder = _folder(data_dir, SOURCE, revision)
        if (folder / "manifest.json").exists():
            return folder
        listing = transport.get_json(TREE_API.format(revision=revision))
    except ThirdPartyError as error:
        raise UniverseError(str(error)) from error
    if listing.get("truncated"):
        raise UniverseError(f"{SOURCE} {revision}: the file listing was truncated")
    published = {e["path"]: e["sha"] for e in listing["tree"] if e.get("type") == "blob"}
    missing = [p for p in wanted if p not in published]
    if missing:
        raise UniverseError(f"{SOURCE} {revision}: not in the repository: {missing}")
    files = []
    staged: list[tuple[Path, Path]] = []
    try:
        for path in sorted(wanted):
            url = RAW_URL.format(revision=revision, path=path)
            target = folder / path
            digest, size = _fetch(transport, url, target)
            partial = target.with_name(target.name + ".part")
            staged.append((partial, target))
            if size > MAX_FILE_BYTES or _git_blob_sha1(partial) != published[path]:
                raise UniverseError(f"{SOURCE} {path}: differs from the hash GitHub publishes")
            files.append({"path": path, "url": url, "sha256": digest, "size": size})
    except (UniverseError, ThirdPartyError, OSError) as error:
        for partial, _ in staged:
            partial.unlink(missing_ok=True)
        if isinstance(error, UniverseError):
            raise
        raise UniverseError(str(error)) from error
    for partial, target in staged:
        os.replace(partial, target)
    _write_manifest(
        folder,
        {
            "source": SOURCE,
            "repository": REPOSITORY,
            "revision": revision,
            "retrieved_at": now.isoformat(),
            "license": "MIT",
            "files": files,
        },
    )
    return folder


# --- build -------------------------------------------------------------------------------------


def _read_csv(folder: Path, path: str) -> pl.DataFrame:
    return pl.read_csv(folder / path, infer_schema=False, null_values=[""], encoding="utf8")


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _rename_chain(
    renames: dict[str, list[tuple[date, str]]], symbol: str, start: date, end: date | None
) -> list[tuple[str, date, date | None]]:
    """The tickers one company traded under between `start` and `end`, as (symbol, from, to).
    A rename takes effect on its effective date; a ticker is only followed forward in time."""
    pieces: list[tuple[str, date, date | None]] = []
    current, since = symbol, start
    while True:
        later = [
            (when, new)
            for when, new in renames.get(current, [])
            if when >= since and (end is None or when < end)
        ]
        if not later:
            pieces.append((current, since, end))
            return pieces
        when, new = min(later)
        if when > since:
            pieces.append((current, since, when))
        current, since = new, when


def _spells(
    key: str, folder: Path, renames: dict[str, list[tuple[date, str]]], report: dict[str, Any]
) -> tuple[pl.DataFrame, dict[date, set[str]]]:
    """Spells for one index as traded, and the dataset's own month-end lists (symbol sets by
    date) for checking. Every spell edge must match an add or remove notice for that stock on
    that date."""
    intervals = _read_csv(folder, f"broad/intervals/{key}.csv")
    snapshots = _read_csv(folder, f"broad/snapshots/{key}.csv")
    changes = _read_csv(folder, f"broad/changes/{key}.csv")
    extra_rows: dict[tuple[str, date], bool] = {}
    for row in snapshots.iter_rows(named=True):
        extra_rows[(row["current_symbol"], date.fromisoformat(row["date"]))] = (
            row["is_extra"] == "True"
        )
    month_ends: dict[date, set[str]] = {}
    for row in snapshots.iter_rows(named=True):
        month_ends.setdefault(date.fromisoformat(row["date"]), set()).add(row["symbol"])
    index_start = date.fromisoformat(report[key]["start"])
    notices: set[tuple[str, str, date]] = set()
    for change in changes.iter_rows(named=True):
        when = date.fromisoformat(change["effective_date"])
        for name in (change["symbol"], change["current_symbol"]):
            notices.add((name, change["action"], when))
    rows: list[dict[str, Any]] = []
    for row in intervals.iter_rows(named=True):
        start, end = date.fromisoformat(row["start"]), _date(row["end"])
        names = (row["symbol_at_entry"], row["current_symbol"])
        for edge, action in ((start, "add"), (end, "remove")):
            if edge is None or (action == "add" and edge == index_start):
                continue
            if not any((name, action, edge) in notices for name in names):
                raise UniverseError(
                    f"{key}: {row['symbol_at_entry']} has a spell edge ({action}) on {edge} "
                    "with no matching change notice for that stock"
                )
        flags = [
            flag
            for (current, day), flag in extra_rows.items()
            if current == row["current_symbol"] and start <= day and (end is None or day < end)
        ]
        is_extra = row["symbol_at_entry"].startswith(DUMMY_PREFIX) or (bool(flags) and all(flags))
        pieces = _rename_chain(renames, row["symbol_at_entry"], start, end)
        for symbol, from_date, to_date in pieces:
            rows.append(
                {
                    "symbol": symbol,
                    "current_symbol": row["current_symbol"],
                    "from_date": from_date,
                    "to_date": to_date,
                    "is_extra": is_extra,
                    "company": row["company"],
                }
            )
        if pieces[-1][0] != row["current_symbol"] and end is None:
            raise UniverseError(
                f"{key}: {row['symbol_at_entry']} should end as {row['current_symbol']} "
                f"but the rename list leaves {pieces[-1][0]}"
            )
    frame = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.String,
            "current_symbol": pl.String,
            "from_date": pl.Date,
            "to_date": pl.Date,
            "is_extra": pl.Boolean,
            "company": pl.String,
        },
    )
    return frame, month_ends


def members_on(
    table: pl.DataFrame, index: str, day: date, *, include_extra: bool = False
) -> list[str]:
    """Symbols that are members of `index` on `day`: `from_date <= day < to_date`. Pure: knows
    nothing about coverage (see `universe`)."""
    spells = table.filter(
        (pl.col("index") == index)
        & (pl.col("from_date") <= day)
        & (pl.col("to_date").is_null() | (pl.col("to_date") > day))
    )
    if not include_extra:
        spells = spells.filter(~pl.col("is_extra"))
    return sorted(spells["symbol"].to_list())


def build_membership(
    data_dir: Path,
    *,
    now: datetime,
    indices: dict[str, tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Build `reference/universe_membership.parquet` from the latest download. Refused whole
    (nothing written) if the table disagrees with the dataset's own month-end lists, if a spell
    starts or ends on a date with no change notice, or if the dataset reports issues."""
    wanted = indices if indices is not None else INDICES
    try:
        folder, manifest = latest_download(data_dir, SOURCE)
    except ThirdPartyError as error:
        raise UniverseError(f"{error} (qp data universe download)") from error
    report = json.loads((folder / "build_report.json").read_text(encoding="utf-8"))
    renames: dict[str, list[tuple[date, str]]] = {}
    for row in _read_csv(folder, "symbol_renames.csv").iter_rows(named=True):
        renames.setdefault(row["old_symbol"], []).append(
            (date.fromisoformat(row["effective_date"]), row["new_symbol"])
        )
    frames, coverage = [], {}
    for index, (key, nominal) in wanted.items():
        if report[key]["issues"] or report[key]["count_fail"]:
            raise UniverseError(f"{index}: the dataset reports issues: {report[key]['issues']}")
        spells, month_ends = _spells(key, folder, renames, report)
        spells = spells.with_columns(pl.lit(index).alias("index"))
        for day, expected in sorted(month_ends.items()):
            got = set(members_on(spells, index, day, include_extra=True))
            if got != expected:
                raise UniverseError(
                    f"{index}: on {day} the table has {sorted(got - expected)} extra and is "
                    f"missing {sorted(expected - got)} against the dataset's own month-end list"
                )
        for day in pl.date_range(
            date.fromisoformat(report[key]["start"]),
            date.fromisoformat(report[key]["end"]),
            "1d",
            eager=True,
        ):
            count = len(members_on(spells, index, day))
            if count != nominal:
                raise UniverseError(f"{index}: {count} members on {day}, expected {nominal}")
        frames.append(spells)
        coverage[index] = {
            "key": key,
            "nominal": nominal,
            "covered_from": date.fromisoformat(report[key]["start"]).isoformat(),
            "covered_through": date.fromisoformat(report[key]["end"]).isoformat(),
            "month_end_lists_checked": len(month_ends),
        }
    table = (
        pl.concat(frames)
        .with_columns(
            pl.lit(SOURCE).alias("source"),
            pl.lit(manifest["revision"]).alias("revision"),
            pl.lit(manifest["retrieved_at"]).alias("retrieved_at"),
        )
        .select(
            "index",
            "symbol",
            "from_date",
            "to_date",
            "current_symbol",
            "company",
            "is_extra",
            "source",
            "revision",
            "retrieved_at",
        )
        .sort("index", "from_date", "symbol")
    )
    target = table_dir(data_dir)
    target.mkdir(parents=True, exist_ok=True)
    temporary = target / (TABLE_NAME + ".tmp")
    table.write_parquet(temporary)
    os.replace(temporary, target / TABLE_NAME)
    summary = {
        "built_at": now.astimezone(UTC).isoformat(),
        "source": SOURCE,
        "revision": manifest["revision"],
        "retrieved_at": manifest["retrieved_at"],
        "indices": coverage,
    }
    (target / COVERAGE_NAME).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


# --- lookup ------------------------------------------------------------------------------------


def load_membership(data_dir: Path) -> tuple[pl.DataFrame, dict[str, dict[str, Any]]]:
    """Every stored spell, holdout years included: for ingestion and checks only
    (`guard.OPERATIONAL`). Research asks `universe`."""
    guard.require_operational("load_membership")
    return _load_membership(data_dir)


def _load_membership(data_dir: Path) -> tuple[pl.DataFrame, dict[str, dict[str, Any]]]:
    """The built table and each index's coverage (dates parsed)."""
    table_file = table_dir(data_dir) / TABLE_NAME
    coverage_file = table_dir(data_dir) / COVERAGE_NAME
    if not table_file.exists() or not coverage_file.exists():
        raise UniverseError(
            f"no universe_membership table in {data_dir}: run `qp data universe download` "
            "then `qp data universe build`"
        )
    summary = json.loads(coverage_file.read_text(encoding="utf-8"))
    coverage = {
        index: {
            **entry,
            "covered_from": date.fromisoformat(entry["covered_from"]),
            "covered_through": date.fromisoformat(entry["covered_through"]),
        }
        for index, entry in summary["indices"].items()
    }
    return pl.read_parquet(table_file), coverage


def holdout_start(config: Path | None = None) -> date:
    """`holdout.start` from `config/validation.yaml`. Never hard-coded here: the gate owns it."""
    path = config if config is not None else VALIDATION_CONFIG_PATH
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        value = loaded["holdout"]["start"]
    except OSError as error:
        raise UniverseError(f"cannot read {path}: {error}") from error
    except (KeyError, TypeError, yaml.YAMLError) as error:
        raise UniverseError(f"{path}: no holdout.start ({error})") from error
    if isinstance(value, date):  # PyYAML parses an unquoted date as a date
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as error:
        raise UniverseError(f"{path}: holdout.start {value!r} is not a date") from error


def universe(
    index: str,
    day: date,
    *,
    data_dir: Path | None = None,
    include_extra: bool = False,
    allow_holdout: bool = False,
    validation_config: Path | None = None,
) -> list[str]:
    """The members of `index` on `day`, as tickers traded on that day, sorted.

    Raises `UniverseError` for an index the dataset does not hold, or a day before its start or
    after the last day it covers. `include_extra` adds zero-price demerger placeholders and the
    Tata Motors DVR line, which push counts above the nominal size on documented days.

    Days on or after `holdout.start` are refused unless `allow_holdout=True` (CLAUDE.md rule 5).
    Only live, paper and the daily run pass it; research code must not. The check comes first, so
    a refused day does not even read the table."""
    if not guard.opened():
        # a caller's config could move the holdout date: honoured only by tests
        if validation_config is not None and guard.testing():
            locked = holdout_start(validation_config)
        else:
            locked = guard.holdout_start()
        if day >= locked and allow_holdout:
            guard.require_operational(f"universe({day}, allow_holdout=True)")
        elif day >= locked:
            raise UniverseError(
                f"{day} is in the locked holdout (holdout.start {locked} in "
                "config/validation.yaml): research must not load it (CLAUDE.md rule 5). Live, "
                "paper and the daily run pass allow_holdout=True; research picks an earlier day."
            )
    if data_dir is None:
        value = os.environ.get("QP_DATA_DIR")
        if not value:
            raise UniverseError("QP_DATA_DIR is not set")
        data_dir = Path(value)
    table, coverage = _load_membership(data_dir)
    if index not in coverage:
        raise UniverseError(
            f"{index}: no membership data (held: {sorted(coverage)}); NIFTY_200 is not in the "
            "marketcalls dataset"
        )
    first, last = coverage[index]["covered_from"], coverage[index]["covered_through"]
    if day < first:
        raise UniverseError(f"{index}: {day} is before the dataset starts ({first})")
    if day > last:
        raise UniverseError(f"{index}: {day} is after the dataset's last day ({last})")
    return members_on(table, index, day, include_extra=include_extra)
