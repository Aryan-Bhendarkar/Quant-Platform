"""The drop-folder importer (P0-10) and `qp data todo`. Every value below is made up."""

import csv
import hashlib
import io
import os
import time
import zipfile
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from filelock import FileLock
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from qp import cli
from qp.data import inbox as ib
from qp.data.store import read_prices

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
OLD_BHAV = "cm03JAN2005bhav.csv"
NEW_BHAV = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv"
OLD_HEADER = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,"
OLD_ROW = "AAA,EQ,10,12,9,11,11.1,10.5,100,1100.5,3-JAN-2005,"
NEW_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,"
    "FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,"
    "PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,"
    "TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)
NEW_ROW = (
    "2026-12-07,2026-12-07,CM,NSE,STK,1,INTEST000001,AAA,EQ,,,,,TEST,20.00,22.00,19.00,21.00,"
    "21.05,20.50,,21.00,,,500,10500.00,7,F1,1,,,,,"
)


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def xlsx(headers: list[str]) -> bytes:
    """A minimal workbook: the importer reads only the header strings."""
    strings = "".join(f"<si><t>{h}</t></si>" for h in headers)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("xl/sharedStrings.xml", f"<sst>{strings}</sst>")
    return buffer.getvalue()


CONTENT: dict[str, bytes] = {
    OLD_BHAV: lines(OLD_HEADER, OLD_ROW).encode(),
    NEW_BHAV: lines(NEW_HEADER, NEW_ROW).encode(),
    "EQUITY_L.csv": lines(
        "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, "
        "ISIN NUMBER, FACE VALUE",
        "AAA,Aaa Limited,EQ,06-OCT-2008,5,1,INTEST000001,5",
    ).encode(),
    "eq_etfseclist.csv": lines(
        "Symbol,Underlying Asset,SecurityName,DateofListing,MarketLot,ISINNumber,FaceValue,"
        "ETF Underlying,Underlying Key",
        "NIFTYBEES,Nifty 50,NIPINDETFNIFTYBEES,08-Jan-02,1,INF204KB14I2,1,EQUITY,Nifty 50",
    ).encode(),
    "namechange.csv": lines(
        "SYMBOL,OLD NAME OF THE COMPANY,NEW NAME OF THE COMPANY,EFFECTIVE DATE",
        "AAA,Old Name,New Name,08-MAR-2016",
    ).encode(),
    "symbolchange.csv": lines(
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE",
        " Aaa Limited,OLD,NEW,30-OCT-2019",
    ).encode(),
    "NSE_trading_holidays_2026.csv": lines(
        "Sr. No,Date,Day,Description", "1,26-Jan-2026,Monday,Republic Day"
    ).encode(),
    "REG_IND081226.csv": lines(
        "ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,Pledge", "NA,AAA,N,A,EQ,100,100"
    ).encode(),
    "CF-CA-equities-01-01-2005-to-31-12-2005.csv": (
        "﻿"
        + lines(
            '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE"',
            '"AAA","Aaa Limited","EQ","Agm","10","18-Jan-2005","-"',
        )
    ).encode("utf-8"),
    "NIFTY 50_Historical_PR_01012005to31122005.csv": lines(
        '"Index Name","Date","Open","High","Low","Close"',
        '"NIFTY 50","30 Dec 2005","2823.95","2845.55","2812.75","2836.55"',
        '"NIFTY 50","29 Dec 2005","2792.75","2829.40","2792.75","2821.95"',
    ).encode(),
    "NIFTY 50_Historical_TR_01012005to31122005.csv": lines(
        '"IndexName","Date","Total Returns Index","Net Total Return Index"',
        '"NIFTY 50","30 Dec 2005","3353.37","3340.97"',
    ).encode(),
    "hist_india_vix_-01-01-2010-to-31-12-2010.csv": (
        "﻿"
        + lines(
            "Date ,Open ,High ,Low ,Close ,Prev. Close ,Change ,% Change ",
            "19-JUL-2010,19.7,20.87,19.36,20.71,19.7,1.01,5.13",
        )
    ).encode("utf-8"),
    "List_of_delisted_Companies.xlsx": xlsx(
        ["Symbol", "ISIN", "Company Name", "Board", "Delisted Date", "Type of Delisting"]
    ),
}

# where each file above must end up, relative to raw/ (the layout the owner filed by hand)
EXPECTED: dict[str, str] = {
    OLD_BHAV: "bhavcopy/2005",
    NEW_BHAV: "bhavcopy/2026",
    "EQUITY_L.csv": "reference/EQUITY_L/2026-12-12",
    "eq_etfseclist.csv": "reference/eq_etfseclist/2026-12-12",
    "namechange.csv": "reference/namechange/2026-12-12",
    "symbolchange.csv": "reference/symbolchange/2026-12-12",
    "NSE_trading_holidays_2026.csv": "reference/holidays",
    "REG_IND081226.csv": "surveillance/reg_ind",
    "CF-CA-equities-01-01-2005-to-31-12-2005.csv": "corporate_actions/equity",
    "NIFTY 50_Historical_PR_01012005to31122005.csv": "index_history/NIFTY_50/PR",
    "NIFTY 50_Historical_TR_01012005to31122005.csv": "index_history/NIFTY_50/TR",
    "hist_india_vix_-01-01-2010-to-31-12-2010.csv": "index_history/INDIA_VIX",
    "List_of_delisted_Companies.xlsx": "reference/delisted/2026-12-12",
}
SOURCE = {
    "NIFTY 50_Historical_PR_01012005to31122005.csv": "niftyindices_manual",
    "NIFTY 50_Historical_TR_01012005to31122005.csv": "niftyindices_manual",
    "hist_india_vix_-01-01-2010-to-31-12-2010.csv": "niftyindices_manual",
}


def drop(data: Path, name: str, content: bytes | None = None) -> Path:
    """Drop a file in the inbox with its modified time pinned to `NOW`.

    The importer reads the file's modified time as "when the owner downloaded it", and that date
    becomes the folder a reference file is filed under. Left at whatever the filesystem set, the
    expected paths below would be today's date and every assertion on them would start failing the
    day after they were written.
    """
    folder = data / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_bytes(CONTENT[name] if content is None else content)
    stamp = NOW.timestamp()
    os.utime(target, (stamp, stamp))
    return target


def run(data: Path, lock: AbstractContextManager[object] | None = None) -> list[ib.Outcome]:
    return ib.process_inbox(data, bhavcopy_lock=lambda: lock or nullcontext(), settle_seconds=0)


def manifest(data: Path) -> list[dict[str, str]]:
    with (data / "raw" / "manifest_manual.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize("name", list(EXPECTED))
def test_each_kind_is_filed_unchanged_and_logged(tmp_path: Path, name: str) -> None:
    drop(tmp_path, name)
    [outcome] = run(tmp_path)
    assert outcome.status == "filed", outcome
    filed = tmp_path / "raw" / EXPECTED[name] / name
    assert filed.read_bytes() == CONTENT[name]
    assert not (tmp_path / "inbox" / name).exists()
    [row] = [r for r in manifest(tmp_path) if r["original_name"] == name]
    assert row["path"] == f"raw/{EXPECTED[name]}/{name}"
    assert row["sha256"] == sha(CONTENT[name])
    assert row["bytes"] == str(len(CONTENT[name]))
    assert row["source"] == SOURCE.get(name, "nse_manual")
    assert row["retrieved_at"].startswith("2026-12-12")  # the file's modified time


def test_retrieved_at_is_the_download_time_not_the_import_time(tmp_path: Path) -> None:
    target = drop(tmp_path, "EQUITY_L.csv")
    downloaded = datetime(2026, 12, 3, 8, 30, tzinfo=UTC).timestamp()
    os.utime(target, (downloaded, downloaded))
    run(tmp_path)
    assert (tmp_path / "raw/reference/EQUITY_L/2026-12-03/EQUITY_L.csv").is_file()
    assert manifest(tmp_path)[0]["retrieved_at"] == "2026-12-03T08:30:00+00:00"


def test_bhavcopy_is_stored_in_prices_daily(tmp_path: Path) -> None:
    drop(tmp_path, OLD_BHAV)
    drop(tmp_path, NEW_BHAV)
    assert [o.status for o in run(tmp_path)] == ["filed", "filed"]
    assert sorted(read_prices(tmp_path)["date"].to_list()) == [date(2005, 1, 3), date(2026, 12, 7)]
    lines_ = (tmp_path / "raw" / "bhavcopy" / "manifest.jsonl").read_text().splitlines()
    assert len(lines_) == 2  # the store's own log is kept too


def test_a_zipped_bhavcopy_is_kept_as_a_zip(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(OLD_BHAV, CONTENT[OLD_BHAV])
    name = OLD_BHAV + ".zip"
    drop(tmp_path, OLD_BHAV, buffer.getvalue()).rename(tmp_path / "inbox" / name)
    [outcome] = run(tmp_path)
    assert outcome.status == "filed", outcome
    assert (tmp_path / "raw/bhavcopy/2005" / name).read_bytes() == buffer.getvalue()


def test_browser_copy_suffix_is_tolerated(tmp_path: Path) -> None:
    drop(tmp_path, "EQUITY_L.csv").rename(tmp_path / "inbox" / "EQUITY_L (1).csv")
    assert [o.status for o in run(tmp_path)] == ["filed"]


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("mystery.csv", b"a,b\n1,2\n", "unknown"),
        ("EQUITY_L.csv", b"", "empty"),
        ("EQUITY_L.csv", b"\x00\x01\x02garbage", "columns"),
        ("EQUITY_L.csv", lines("SYMBOL,NAME OF COMPANY, SERIES, ISIN NUMBER").encode(), "no rows"),
        (
            "namechange.csv",
            CONTENT["namechange.csv"].replace(b"08-MAR-2016", b"2016-03-08"),
            "date",
        ),
        ("namechange.csv", CONTENT["eq_etfseclist.csv"], "columns"),
        (OLD_BHAV, CONTENT[OLD_BHAV].replace(b",3-JAN-2005,", b",4-JAN-2005,"), "file name"),
        (
            "NIFTY 50_Historical_PR_01012005to31122005.csv",
            CONTENT["NIFTY 50_Historical_PR_01012005to31122005.csv"].replace(b"NIFTY 50", b"NIFTY"),
            "index",
        ),
        (
            "NIFTY 50_Historical_PR_01012005to31122005.csv",
            CONTENT["NIFTY 50_Historical_TR_01012005to31122005.csv"],
            "columns",
        ),
        (
            "NIFTY 50_Historical_PR_01012005to31122005.csv",
            CONTENT["NIFTY 50_Historical_PR_01012005to31122005.csv"].replace(
                b"29 Dec 2005", b"30 Dec 2005"
            ),
            "duplicate",
        ),
        (
            "NIFTY 50_Historical_PR_01012005to31122005.csv",
            CONTENT["NIFTY 50_Historical_PR_01012005to31122005.csv"].replace(
                b"30 Dec 2005", b"30 Dec 2006"
            ),
            "outside",
        ),
        (
            "NIFTY 50_Historical_PR_01012005to31122005.csv",
            CONTENT["NIFTY 50_Historical_PR_01012005to31122005.csv"].replace(b'"2836.55"', b'"-"'),
            "close",
        ),
        ("REG_IND999999.csv", CONTENT["REG_IND081226.csv"], "date"),
        ("List_of_delisted_Companies.xlsx", b"PK not a workbook", "workbook"),
        ("List_of_delisted_Companies.xlsx", xlsx(["Foo"]), "columns"),
        (
            "CF-CA-equities-01-01-2005-to-31-12-2005.csv",
            CONTENT["CF-CA-equities-01-01-2005-to-31-12-2005.csv"].replace(
                b"18-Jan-2005", b"18-Jan-2006"
            ),
            "outside",
        ),
    ],
)
def test_broken_files_are_rejected_with_a_reason_and_kept(
    tmp_path: Path, name: str, content: bytes, reason: str
) -> None:
    drop(tmp_path, name, content)
    [outcome] = run(tmp_path)
    assert outcome.status == "rejected"
    assert reason in outcome.detail.lower(), outcome.detail
    kept = tmp_path / "inbox" / "rejected" / name
    assert kept.read_bytes() == content
    assert reason in kept.with_name(name + ".reason.txt").read_text().lower()
    assert not (tmp_path / "inbox" / name).exists()
    assert not (tmp_path / "raw" / "manifest_manual.csv").exists()


def test_nothing_is_lost_when_a_rejected_name_is_reused(tmp_path: Path) -> None:
    drop(tmp_path, "EQUITY_L.csv", b"first")
    run(tmp_path)
    drop(tmp_path, "EQUITY_L.csv", b"second")
    run(tmp_path)
    kept = sorted(p.read_bytes() for p in (tmp_path / "inbox" / "rejected").glob("EQUITY_L*.csv"))
    assert kept == [b"first", b"second"]


def test_running_twice_does_not_file_twice(tmp_path: Path) -> None:
    for name in EXPECTED:
        drop(tmp_path, name)
    run(tmp_path)
    before = (tmp_path / "raw" / "manifest_manual.csv").read_bytes()
    filed_before = sorted(p for p in (tmp_path / "raw").rglob("*") if p.is_file())
    for name in EXPECTED:
        drop(tmp_path, name)  # the owner downloads the same files again
    outcomes = run(tmp_path)
    assert {o.status for o in outcomes} == {"duplicate"}
    # a re-download is logged as a new retrieval, but no file is filed twice
    after = (tmp_path / "raw" / "manifest_manual.csv").read_bytes()
    assert after.startswith(before)
    assert sorted(p for p in (tmp_path / "raw").rglob("*") if p.is_file()) == filed_before
    assert len(list((tmp_path / "inbox" / "duplicates").iterdir())) == len(EXPECTED)
    assert run(tmp_path) == []  # an empty inbox is not an error


def test_same_name_different_content_never_overwrites(tmp_path: Path) -> None:
    drop(tmp_path, "NSE_trading_holidays_2026.csv")
    run(tmp_path)
    revised = CONTENT["NSE_trading_holidays_2026.csv"] + b"2,02-Mar-2026,Monday,Holi\n"
    drop(tmp_path, "NSE_trading_holidays_2026.csv", revised)
    [outcome] = run(tmp_path)
    assert outcome.status == "filed"
    folder = tmp_path / "raw" / "reference" / "holidays"
    assert sorted(p.read_bytes() for p in folder.iterdir()) == sorted(
        [CONTENT["NSE_trading_holidays_2026.csv"], revised]
    )
    assert len(manifest(tmp_path)) == 2


def test_existing_manifest_rows_are_never_rewritten(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    old = (
        b"path,original_name,bytes,sha256,source,retrieved_at\r\n"
        b"raw/x/a.csv,a.csv,1,abc,nse_manual,2026-12-09\r\n"
    )
    (raw / "manifest_manual.csv").write_bytes(old)
    drop(tmp_path, "EQUITY_L.csv")
    run(tmp_path)
    after = (raw / "manifest_manual.csv").read_bytes()
    assert after.startswith(old)
    assert after[len(old) :].endswith(b"\r\n")  # follows the file's own line endings
    assert len(manifest(tmp_path)) == 2


def test_a_file_already_filed_by_hand_is_recognised(tmp_path: Path) -> None:
    filed = tmp_path / "raw/reference/EQUITY_L/2026-12-12/EQUITY_L.csv"
    filed.parent.mkdir(parents=True)
    filed.write_bytes(CONTENT["EQUITY_L.csv"])
    drop(tmp_path, "EQUITY_L.csv")
    [outcome] = run(tmp_path)
    assert outcome.status == "duplicate"
    assert [r["path"] for r in manifest(tmp_path)] == [
        "raw/reference/EQUITY_L/2026-12-12/EQUITY_L.csv"
    ]


def test_unfinished_downloads_and_folders_are_left_alone(tmp_path: Path) -> None:
    drop(tmp_path, "EQUITY_L.csv", b"half").rename(tmp_path / "inbox" / "EQUITY_L.csv.crdownload")
    (tmp_path / "inbox" / "third_party").mkdir()
    (tmp_path / "inbox" / "~$notes.xlsx").write_bytes(b"lock")
    outcomes = run(tmp_path)
    assert {o.status for o in outcomes} == {"skipped"}
    assert (tmp_path / "inbox" / "EQUITY_L.csv.crdownload").read_bytes() == b"half"
    assert (tmp_path / "inbox" / "third_party").is_dir()
    assert not (tmp_path / "inbox" / "rejected").exists()


def test_missing_inbox_is_an_empty_run(tmp_path: Path) -> None:
    assert run(tmp_path) == []


def test_a_conflicting_bhavcopy_is_rejected_and_the_store_kept(tmp_path: Path) -> None:
    drop(tmp_path, OLD_BHAV)
    run(tmp_path)
    revised = CONTENT[OLD_BHAV].replace(b",11,11.1,", b",11.5,11.1,")
    drop(tmp_path, OLD_BHAV, revised)
    [outcome] = run(tmp_path)
    assert outcome.status == "rejected"
    assert "differs" in outcome.detail
    assert read_prices(tmp_path)["close"].to_list() == [11.0]
    assert (tmp_path / "inbox/rejected" / OLD_BHAV).read_bytes() == revised


def test_bhavcopy_waits_while_the_daily_run_holds_the_lock(tmp_path: Path) -> None:
    drop(tmp_path, OLD_BHAV)
    drop(tmp_path, "EQUITY_L.csv")
    with FileLock(tmp_path / "daily.lock", timeout=0):
        statuses = {
            o.name: o.status
            for o in ib.process_inbox(
                tmp_path,
                bhavcopy_lock=lambda: FileLock(tmp_path / "daily.lock", timeout=0),
                settle_seconds=0,
            )
        }
    assert statuses == {OLD_BHAV: "deferred", "EQUITY_L.csv": "filed"}
    assert (tmp_path / "inbox" / OLD_BHAV).is_file()  # still there for the next run
    assert not (tmp_path / "prices_daily").exists()
    assert [o.status for o in run(tmp_path)] == ["filed"]


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    content=st.binary(max_size=300),
    name=st.sampled_from([*list(EXPECTED), "junk.bin", "REG_IND010120.csv"]),
)
def test_any_bytes_are_either_filed_or_kept_whole(
    tmp_path_factory: pytest.TempPathFactory, content: bytes, name: str
) -> None:
    """The importer never crashes on a bad file and never loses one."""
    data = tmp_path_factory.mktemp("prop")
    drop(data, name, content)
    [outcome] = run(data)
    assert outcome.status in {"filed", "rejected"}
    held = [p.read_bytes() for p in data.rglob("*") if p.is_file() and not p.name.endswith(".txt")]
    assert content in held


def test_cli_reports_and_exits_nonzero_on_a_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    drop(tmp_path, "EQUITY_L.csv")
    drop(tmp_path, "mystery.csv", b"x")
    result = CliRunner().invoke(cli.app, ["data", "inbox", "--settle", "0"])
    assert result.exit_code == 1
    assert "filed" in result.output
    assert "EQUITY_L.csv" in result.output
    assert "mystery.csv" in result.output
    assert "1 filed, 0 duplicate, 1 rejected" in result.output


def test_cli_inbox_on_an_empty_folder_is_fine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(cli.app, ["data", "inbox", "--settle", "0"])
    assert result.exit_code == 0
    assert "empty" in result.output


# ---- qp data todo -------------------------------------------------------------------------

TODAY = date(2026, 12, 12)
DOC = """# Owner downloads

## A. Reference files

| # | File | Where |
| --- | --- | --- |
| 1 | Delisted list <!-- todo: reference delisted --> | nseindia.com -> Regulations -> Delisting |
| 2 | Holidays <!-- todo: holidays --> | nseindia.com -> Resources -> Holidays |
| 3 | Corporate actions <!-- todo: corporate_actions --> | nseindia.com -> Companies -> CA |

## B. Index history

- NIFTY 50 <!-- todo: index NIFTY_50 -->
- INDIA VIX <!-- todo: index_flat INDIA_VIX -->

## C. Verification

- Verification files <!-- todo: verification -->
- Email NSE <!-- todo: manual -->
"""


def row(path: str, retrieved: str) -> dict[str, str]:
    return {"path": path, "retrieved_at": retrieved}


def test_todo_lists_everything_when_nothing_is_filed(tmp_path: Path) -> None:
    items = ib.parse_todo(DOC)
    found = ib.outstanding(items, [], TODAY, verification_list=False)
    assert [i.item.label for i in found if i.reason] == [
        "Delisted list",
        "Holidays",
        "Corporate actions",
        "NIFTY 50",
        "INDIA VIX",
        "Verification files",
    ]
    first = found[0]
    assert "Regulations -> Delisting" in first.item.where  # the exact page path is carried
    assert first.item.section == "A. Reference files"


def test_todo_marks_fresh_files_done_and_old_ones_stale() -> None:
    items = ib.parse_todo(DOC)
    rows = [
        row("raw/reference/delisted/2026-12-09/x.xlsx", "2026-12-09"),
        row("raw/reference/holidays/NSE_trading_holidays_2026.csv", "2026-12-09"),
        row("raw/index_history/NIFTY_50/PR/NIFTY 50_Historical_PR_01012026to09122026.csv", "x"),
        row("raw/index_history/NIFTY_50/TR/NIFTY 50_Historical_TR_01012026to09122026.csv", "x"),
        row("raw/index_history/INDIA_VIX/hist_india_vix_-01-01-2026-to-09-12-2026.csv", "x"),
    ]
    status = {i.item.label: i.reason for i in ib.outstanding(items, rows, TODAY, False)}
    assert status["Delisted list"] == ""
    assert status["Holidays"] == ""
    assert status["NIFTY 50"] == ""
    assert status["INDIA VIX"] == ""
    stale = ib.outstanding(items, rows, date(2027, 2, 20), False)
    assert {i.item.label for i in stale if i.reason} >= {"Delisted list", "NIFTY 50", "Holidays"}


def test_todo_wants_the_current_years_holiday_file() -> None:
    items = ib.parse_todo(DOC)
    rows = [row("raw/reference/holidays/NSE_trading_holidays_2026.csv", "2026-12-09")]
    done = {i.item.label: i.reason for i in ib.outstanding(items, rows, TODAY, False)}
    new_year = {
        i.item.label: i.reason for i in ib.outstanding(items, rows, date(2027, 1, 5), False)
    }
    assert done["Holidays"] == ""
    assert "2027" in new_year["Holidays"]


def test_todo_corporate_actions_need_every_year_and_a_recent_end() -> None:
    items = ib.parse_todo(DOC)
    years = [
        row(f"raw/corporate_actions/equity/CF-CA-equities-01-01-{y}-to-31-12-{y}.csv", "x")
        for y in range(2005, 2026)
    ]
    reason = {i.item.label: i.reason for i in ib.outstanding(items, years, TODAY, False)}
    assert "2026" in reason["Corporate actions"]
    current = [
        *years,
        row("raw/corporate_actions/equity/CF-CA-equities-01-01-2026-to-11-12-2026.csv", "x"),
    ]
    reason = {i.item.label: i.reason for i in ib.outstanding(items, current, TODAY, False)}
    assert reason["Corporate actions"] == ""
    missing = [r for r in current if "-2010-" not in r["path"]]
    reason = {i.item.label: i.reason for i in ib.outstanding(items, missing, TODAY, False)}
    assert "2010" in reason["Corporate actions"]


def test_todo_index_needs_both_price_and_tri() -> None:
    items = ib.parse_todo(DOC)
    rows = [row("raw/index_history/NIFTY_50/PR/NIFTY 50_Historical_PR_01012026to09122026.csv", "x")]
    reason = {i.item.label: i.reason for i in ib.outstanding(items, rows, TODAY, False)}
    assert "TR" in reason["NIFTY 50"]


def test_todo_verification_list_and_manual_items() -> None:
    items = ib.parse_todo(DOC)
    waiting = {i.item.label: i.reason for i in ib.outstanding(items, [], TODAY, False)}
    assert "P0-13" in waiting["Verification files"]
    assert "Email NSE" not in waiting  # cannot be checked by a file: listed separately
    listed = {i.item.label: i.reason for i in ib.outstanding(items, [], TODAY, True)}
    assert "Verification files" in listed
    assert [i.label for i in ib.manual_items(items)] == ["Email NSE"]


def test_unknown_todo_tag_is_an_error() -> None:
    with pytest.raises(ib.InboxError, match="nonsense"):
        ib.parse_todo("- thing <!-- todo: nonsense -->\n")


def test_the_real_owner_downloads_file_parses() -> None:
    """Every checked row of docs/owner-downloads.md carries a known tag (no drift)."""
    text = (Path(__file__).parents[1] / "docs" / "owner-downloads.md").read_text(encoding="utf-8")
    items = ib.parse_todo(text)
    assert len(items) >= 15
    assert all(i.where for i in items if i.check != "manual")
    for needed in ("EQUITY_L", "delisted", "symbolchange", "namechange", "eq_etfseclist"):
        assert any(i.arg == needed for i in items), needed


def test_cli_todo_prints_outstanding_items_and_page_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    doc = tmp_path / "owner-downloads.md"
    doc.write_text(DOC, encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["data", "todo", "--file", str(doc)])
    assert result.exit_code == 0
    assert "Delisted list" in result.output
    assert "Regulations -> Delisting" in result.output
    assert "Email NSE" in result.output


def test_cli_todo_output_is_ascii_for_the_windows_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    real = Path(__file__).parents[1] / "docs" / "owner-downloads.md"
    result = CliRunner().invoke(cli.app, ["data", "todo", "--file", str(real), "--all"])
    assert result.exit_code == 0
    assert result.output.isascii()
    assert "Regulations -> Delisting" in result.output


def test_a_fresh_file_is_left_for_the_next_run(tmp_path: Path) -> None:
    """A file still being written is left alone. This is the one test that needs a real, recent
    modified time rather than `drop`'s pinned one."""
    target = drop(tmp_path, "EQUITY_L.csv")
    now = time.time()
    os.utime(target, (now, now))
    [outcome] = ib.process_inbox(tmp_path, bhavcopy_lock=nullcontext, settle_seconds=60)
    assert outcome.status == "skipped"
    assert (tmp_path / "inbox" / "EQUITY_L.csv").is_file()


def test_a_corrupt_zip_does_not_stop_the_run(tmp_path: Path) -> None:
    drop(tmp_path, "List_of_delisted_Companies.xlsx", b"PK\x03\x04 truncated")
    drop(tmp_path, "EQUITY_L.csv")
    statuses = {o.name: o.status for o in run(tmp_path)}
    assert statuses["EQUITY_L.csv"] == "filed"
    assert statuses["List_of_delisted_Companies.xlsx"] in {"rejected", "skipped"}


def test_a_redownload_of_unchanged_bytes_counts_as_fresh(tmp_path: Path) -> None:
    first = drop(tmp_path, "EQUITY_L.csv")
    old = datetime(2026, 10, 1, tzinfo=UTC).timestamp()
    os.utime(first, (old, old))
    run(tmp_path)
    items = ib.parse_todo("- E <!-- todo: reference EQUITY_L -->\n")
    stale = ib.outstanding(items, manifest(tmp_path), date(2026, 12, 12), False)
    assert stale[0].reason
    drop(tmp_path, "EQUITY_L.csv")  # same bytes, downloaded today
    run(tmp_path)
    fresh = ib.outstanding(items, manifest(tmp_path), date(2026, 12, 12), False)
    assert fresh[0].reason == ""


def test_the_same_bhavcopy_day_as_a_zip_is_filed_beside_the_csv(tmp_path: Path) -> None:
    drop(tmp_path, OLD_BHAV)
    run(tmp_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(OLD_BHAV, CONTENT[OLD_BHAV])
    zipped = drop(tmp_path, OLD_BHAV, buffer.getvalue()).rename(
        tmp_path / "inbox" / (OLD_BHAV + ".zip")
    )
    [outcome] = run(tmp_path)
    assert outcome.status == "filed", outcome
    assert (tmp_path / "raw/bhavcopy/2005" / zipped.name).read_bytes() == buffer.getvalue()
    assert not zipped.exists()
