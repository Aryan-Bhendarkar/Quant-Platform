"""Third-party bhavcopy history (ADR 0014): pinned downloads and the data-only import.

Every price below is a made-up value. Files are written in the datasets' own column layouts.
"""

import hashlib
import io
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from qp.data import third_party as tp
from qp.data.bhavcopy import SCHEMA
from qp.data.store import read_prices, read_year, write_year

TEJ_REV = "a" * 40
N4ME_REV = "b" * 40
NOW = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)


def tej_frame(rows: list[tuple[date, str, str, float]]) -> pl.DataFrame:
    """TejHQ `nse/year=YYYY` layout."""
    return pl.DataFrame(
        {
            "date": [r[0] for r in rows],
            "symbol": [r[1] for r in rows],
            "series": [r[2] for r in rows],
            "isin": ["INTEST000001"] * len(rows),
            "name": ["TEST"] * len(rows),
            "open": [r[3] for r in rows],
            "high": [r[3] + 1 for r in rows],
            "low": [r[3] - 1 for r in rows],
            "close": [r[3] for r in rows],
            "last": [r[3] for r in rows],
            "prev_close": [r[3] for r in rows],
            "volume": [100] * len(rows),
            "turnover": [r[3] * 100 for r in rows],
            "trades": [5] * len(rows),
            "year": [r[0].year for r in rows],
            "month": [r[0].month for r in rows],
        },
        schema_overrides={"year": pl.Int32, "month": pl.Int8},
    )


def n4me_frame(rows: list[tuple[date, str, str, float]]) -> pl.DataFrame:
    """NSEDATA4ME `data/store/<symbol>.parquet` layout (date as a naive datetime, no `last`)."""
    return pl.DataFrame(
        {
            "date": [datetime(r[0].year, r[0].month, r[0].day) for r in rows],  # noqa: DTZ001
            "symbol": [r[1] for r in rows],
            "series": [r[2] for r in rows],
            "isin": [None] * len(rows),
            "open": [r[3] for r in rows],
            "high": [r[3] + 1 for r in rows],
            "low": [r[3] - 1 for r in rows],
            "close": [r[3] for r in rows],
            "prev_close": [r[3] for r in rows],
            "volume": [100] * len(rows),
            "turnover": [r[3] * 100 for r in rows],
            "trades": [5] * len(rows),
            "deliv_qty": [50] * len(rows),
            "deliv_pct": [50.0] * len(rows),
            "adj_factor": [1.0] * len(rows),
        },
        schema_overrides={"isin": pl.String},
    )


def parquet_bytes(frame: pl.DataFrame) -> bytes:
    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    return buffer.getvalue()


def n4me_zip(members: dict[str, pl.DataFrame]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"NSEDATA4ME-{N4ME_REV}/data/meta.json", "{}")
        for name, frame in members.items():
            archive.writestr(f"NSEDATA4ME-{N4ME_REV}/data/store/{name}", parquet_bytes(frame))
    return buffer.getvalue()


class FakeTransport:
    def __init__(self, json_by_url: dict[str, Any], files: dict[str, bytes]) -> None:
        self.json_by_url = json_by_url
        self.files = files
        self.downloads: list[str] = []

    def get_json(self, url: str) -> Any:
        return self.json_by_url[url]

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.downloads.append(url)
        content = self.files[url]
        destination.write_bytes(content)
        return hashlib.sha256(content).hexdigest(), len(content)


def tej_transport(files: dict[str, bytes], *, wrong_hash: bool = False) -> FakeTransport:
    listing = [{"type": "directory", "path": "nse/year=2010", "size": 0}]
    for path, content in files.items():
        digest = hashlib.sha256(b"other" if wrong_hash else content).hexdigest()
        listing.append(
            {
                "type": "file",
                "path": path,
                "size": len(content),
                "lfs": {"oid": digest, "size": len(content)},
            }
        )
    return FakeTransport(
        {
            f"{tp.TEJHQ_API}/revision/main": {"sha": TEJ_REV},
            f"{tp.TEJHQ_API}/tree/{TEJ_REV}/nse?recursive=true": listing,
        },
        {f"{tp.TEJHQ_FILES}/{TEJ_REV}/{p}": c for p, c in files.items()},
    )


def n4me_transport(content: bytes) -> FakeTransport:
    return FakeTransport(
        {tp.NSEDATA4ME_BRANCH_API: {"commit": {"sha": N4ME_REV}}},
        {tp.NSEDATA4ME_ZIP.format(revision=N4ME_REV): content},
    )


TEJ_2010 = "nse/year=2010/nse_2010.parquet"
D2009 = date(2009, 12, 31)
D2010 = date(2010, 1, 4)


def download_both(
    data_dir: Path,
    tej_rows: list[tuple[date, str, str, float]],
    n4me_members: dict[str, list[tuple[date, str, str, float]]],
) -> None:
    by_year: dict[int, list[tuple[date, str, str, float]]] = {}
    for row in tej_rows:
        by_year.setdefault(row[0].year, []).append(row)
    files = {
        f"nse/year={y}/nse_{y}.parquet": parquet_bytes(tej_frame(rows))
        for y, rows in by_year.items()
    }
    tp.download_tejhq(data_dir, tej_transport(files), now=NOW)
    members = {name: n4me_frame(rows) for name, rows in n4me_members.items()}
    tp.download_nsedata4me(data_dir, n4me_transport(n4me_zip(members)), now=NOW)


# --- downloads ---------------------------------------------------------------------------------


def test_tejhq_download_is_pinned_hashed_and_recorded(tmp_path: Path) -> None:
    content = parquet_bytes(tej_frame([(D2010, "AAA", "EQ", 10.0)]))
    transport = tej_transport({TEJ_2010: content, "README.md": b"ignored"})
    folder = tp.download_tejhq(tmp_path, transport, now=NOW)

    assert folder == tmp_path / "raw" / "third_party" / "tejhq" / TEJ_REV
    assert (folder / TEJ_2010).read_bytes() == content
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["revision"] == TEJ_REV
    assert manifest["retrieved_at"] == NOW.isoformat()
    [entry] = manifest["files"]
    assert entry["path"] == TEJ_2010
    assert entry["url"] == f"{tp.TEJHQ_FILES}/{TEJ_REV}/{TEJ_2010}"  # pinned, never `main`
    assert entry["sha256"] == hashlib.sha256(content).hexdigest()


def test_tejhq_download_refuses_a_file_whose_hash_differs(tmp_path: Path) -> None:
    content = parquet_bytes(tej_frame([(D2010, "AAA", "EQ", 10.0)]))
    with pytest.raises(tp.ThirdPartyError, match="SHA-256"):
        tp.download_tejhq(tmp_path, tej_transport({TEJ_2010: content}, wrong_hash=True), now=NOW)
    folder = tmp_path / "raw" / "third_party" / "tejhq" / TEJ_REV
    assert not (folder / "manifest.json").exists()
    assert not (folder / TEJ_2010).exists()


def test_a_complete_download_is_not_fetched_again(tmp_path: Path) -> None:
    files = {TEJ_2010: parquet_bytes(tej_frame([(D2010, "AAA", "EQ", 10.0)]))}
    tp.download_tejhq(tmp_path, tej_transport(files), now=NOW)
    again = tej_transport(files)
    tp.download_tejhq(tmp_path, again, now=NOW)
    assert again.downloads == []


def test_nsedata4me_download_keeps_the_zip_unchanged(tmp_path: Path) -> None:
    content = n4me_zip({"aaa.parquet": n4me_frame([(D2009, "AAA", "EQ", 10.0)])})
    folder = tp.download_nsedata4me(tmp_path, n4me_transport(content), now=NOW)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    [entry] = manifest["files"]
    assert (folder / entry["path"]).read_bytes() == content
    assert entry["url"] == tp.NSEDATA4ME_ZIP.format(revision=N4ME_REV)
    assert manifest["revision"] == N4ME_REV


def test_nsedata4me_download_refuses_a_zip_without_price_files(tmp_path: Path) -> None:
    with pytest.raises(tp.ThirdPartyError, match="no price files"):
        tp.download_nsedata4me(tmp_path, n4me_transport(n4me_zip({})), now=NOW)
    folder = tmp_path / "raw" / "third_party" / "nsedata4me" / N4ME_REV
    assert not (folder / "manifest.json").exists()


# --- import ------------------------------------------------------------------------------------


def test_import_takes_each_source_only_for_its_years(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0), (D2010, "AAA", "EQ", 20.0)]},
    )
    report = tp.import_history(tmp_path, now=NOW)

    stored = read_prices(tmp_path).sort("date")
    assert stored.select("date", "source").rows() == [(D2009, "nsedata4me"), (D2010, "tejhq")]
    assert stored.schema == pl.Schema(SCHEMA)
    assert report["years"]["2009"]["added"] == 1
    assert report["years"]["2010"]["added"] == 1


def test_import_normalises_to_the_prices_daily_schema(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    tp.import_history(tmp_path, now=NOW)
    stored = read_prices(tmp_path).sort("date")
    # 16:30 IST on the session date is 11:00 UTC
    assert stored["as_of"].to_list() == [
        datetime(2009, 12, 31, 11, 0, tzinfo=UTC),
        datetime(2010, 1, 4, 11, 0, tzinfo=UTC),
    ]
    assert stored["last"].to_list() == [None, 20.0]  # NSEDATA4ME has no last-traded price


def test_import_keeps_eq_be_bz_and_drops_other_series(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0), (D2010, "BBB", "BE", 5.0)],
        n4me_members={
            "aaa.parquet": [(D2009, "AAA", "EQ", 10.0)],
            "ccc.parquet": [(D2009, "CCC", "SM", 7.0), (D2009, "DDD", "BZ", 3.0)],
        },
    )
    tp.import_history(tmp_path, now=NOW)
    stored = read_prices(tmp_path)
    assert sorted(stored.select("symbol", "series").rows()) == [
        ("AAA", "EQ"),
        ("AAA", "EQ"),
        ("BBB", "BE"),
        ("DDD", "BZ"),
    ]


def test_official_rows_are_kept_and_differences_reported(tmp_path: Path) -> None:
    official = tp.normalise_tejhq(tej_frame([(D2010, "AAA", "EQ", 20.0)])).with_columns(
        pl.lit("nse_manual").alias("source")
    )
    write_year(tmp_path, 2010, official)
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.5), (date(2010, 1, 5), "AAA", "EQ", 21.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    report = tp.import_history(tmp_path, now=NOW)

    year = read_year(tmp_path, 2010).sort("date")
    assert year.select("date", "close", "source").rows() == [
        (D2010, 20.0, "nse_manual"),  # never overwritten
        (date(2010, 1, 5), 21.0, "tejhq"),
    ]
    check = report["years"]["2010"]["against_stored"]
    assert check["matched"] == 1
    assert check["price_mismatches"] == 1
    assert check["samples"][0]["symbol"] == "AAA"


def test_overlapping_sources_are_compared_not_merged(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0), (D2010, "BBB", "EQ", 30.0)],
        n4me_members={
            "aaa.parquet": [(D2009, "AAA", "EQ", 10.0), (D2010, "AAA", "EQ", 20.0)],
            "bbb.parquet": [(D2010, "BBB", "EQ", 31.0)],
            "ccc.parquet": [(D2010, "CCC", "EQ", 5.0)],
        },
    )
    report = tp.import_history(tmp_path, now=NOW)

    overlap = report["years"]["2010"]["tejhq_vs_nsedata4me"]
    assert overlap["matched"] == 2
    assert overlap["price_mismatches"] == 1
    assert overlap["only_right"] == 1  # CCC: NSEDATA4ME only
    assert "CCC" not in read_year(tmp_path, 2010)["symbol"].to_list()


def test_import_twice_adds_nothing(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    tp.import_history(tmp_path, now=NOW)
    before = read_prices(tmp_path)
    report = tp.import_history(tmp_path, now=NOW)
    assert all(year["added"] == 0 for year in report["years"].values())
    assert read_prices(tmp_path).equals(before)


def test_a_bad_row_rejects_the_import_and_writes_nothing(tmp_path: Path) -> None:
    bad = tej_frame([(D2010, "AAA", "EQ", 20.0)]).with_columns(pl.lit(1.0).alias("high"))
    tp.download_tejhq(tmp_path, tej_transport({TEJ_2010: parquet_bytes(bad)}), now=NOW)
    content = n4me_zip({"aaa.parquet": n4me_frame([(D2009, "AAA", "EQ", 10.0)])})
    tp.download_nsedata4me(tmp_path, n4me_transport(content), now=NOW)

    with pytest.raises(tp.ThirdPartyError, match="high below low"):
        tp.import_history(tmp_path, now=NOW)
    assert read_prices(tmp_path).is_empty()


def test_a_changed_raw_file_is_refused(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    kept = tmp_path / "raw" / "third_party" / "tejhq" / TEJ_REV / TEJ_2010
    kept.write_bytes(parquet_bytes(tej_frame([(D2010, "AAA", "EQ", 99.0)])))
    with pytest.raises(tp.ThirdPartyError, match="changed since download"):
        tp.import_history(tmp_path, now=NOW)


def test_import_needs_both_downloads(tmp_path: Path) -> None:
    with pytest.raises(tp.ThirdPartyError, match="download"):
        tp.import_history(tmp_path, now=NOW)


@pytest.mark.leakage
def test_rows_not_yet_known_at_import_time_are_dropped(tmp_path: Path) -> None:
    today = date(2026, 12, 11)  # NOW is 11:30 IST, before the 16:30 close is published
    download_both(
        tmp_path,
        tej_rows=[(date(2026, 12, 10), "AAA", "EQ", 20.0), (today, "AAA", "EQ", 21.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    tp.import_history(tmp_path, now=NOW)
    assert read_year(tmp_path, 2026)["date"].to_list() == [date(2026, 12, 10)]


@pytest.mark.leakage
def test_every_imported_row_is_known_only_after_its_close(tmp_path: Path) -> None:
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    tp.import_history(tmp_path, now=NOW)
    close_utc = pl.col("date").cast(pl.Datetime("us", "UTC")) + pl.duration(hours=11)
    assert read_prices(tmp_path).select((pl.col("as_of") >= close_utc).all()).item()


def test_a_newer_revision_adds_missing_rows_but_never_on_official_days(tmp_path: Path) -> None:
    official = tp.normalise_tejhq(tej_frame([(D2010, "AAA", "EQ", 20.0)])).with_columns(
        pl.lit("nse_manual").alias("source")
    )
    early = tp.normalise_tejhq(tej_frame([(date(2010, 1, 5), "AAA", "EQ", 21.0)]))
    write_year(tmp_path, 2010, pl.concat([official, early]))
    download_both(
        tmp_path,
        tej_rows=[
            (D2010, "AAA", "EQ", 20.0),
            (D2010, "BBB", "EQ", 30.0),  # not in the official day: reported, not added
            (date(2010, 1, 5), "AAA", "EQ", 21.0),
            (date(2010, 1, 5), "BBB", "EQ", 31.0),  # missing from the earlier revision: added
        ],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    report = tp.import_history(tmp_path, now=NOW)

    year = read_year(tmp_path, 2010).sort("date", "symbol")
    assert year.select("date", "symbol", "source").rows() == [
        (D2010, "AAA", "nse_manual"),
        (date(2010, 1, 5), "AAA", "tejhq"),
        (date(2010, 1, 5), "BBB", "tejhq"),
    ]
    assert report["years"]["2010"]["added"] == 1
    assert report["years"]["2010"]["against_stored"]["only_right"] == 1


def test_differences_against_stored_rows_are_problems(tmp_path: Path) -> None:
    official = tp.normalise_tejhq(tej_frame([(D2010, "AAA", "EQ", 20.0)])).with_columns(
        pl.lit("nse_manual").alias("source")
    )
    write_year(tmp_path, 2010, official)
    download_both(
        tmp_path,
        tej_rows=[(D2010, "AAA", "EQ", 20.0)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    assert tp.problems(tp.import_history(tmp_path, now=NOW)) == []

    download_both(
        tmp_path / "other",
        tej_rows=[(D2010, "AAA", "EQ", 20.5)],
        n4me_members={"aaa.parquet": [(D2009, "AAA", "EQ", 10.0)]},
    )
    write_year(tmp_path / "other", 2010, official)
    [problem] = tp.problems(tp.import_history(tmp_path / "other", now=NOW))
    assert problem.startswith("2010: 1 price")


def test_a_zip_member_with_an_implausible_compression_ratio_is_refused(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"NSEDATA4ME-{N4ME_REV}/data/store/aaa.parquet", b"\0" * (4 << 20))
    with pytest.raises(tp.ThirdPartyError, match="compression ratio"):
        tp.download_nsedata4me(tmp_path, n4me_transport(buffer.getvalue()), now=NOW)
    assert not (
        tmp_path / "raw" / "third_party" / "nsedata4me" / N4ME_REV / "manifest.json"
    ).exists()


def test_a_zip_member_over_the_size_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = n4me_zip({"aaa.parquet": n4me_frame([(D2009, "AAA", "EQ", 10.0)])})
    monkeypatch.setattr(tp, "MAX_MEMBER_BYTES", 100)
    with pytest.raises(tp.ThirdPartyError, match="too large"):
        tp.download_nsedata4me(tmp_path, n4me_transport(content), now=NOW)
