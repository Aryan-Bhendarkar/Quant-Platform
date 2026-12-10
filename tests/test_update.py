"""`qp data update`: import one session's bhavcopy from the inbox folder. Made-up rows."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pipelines.steps import BrokerFactory, default_steps
from qp import cli
from qp.data.calendar import IST
from qp.data.smartapi import SmartApiError, read_broker_prices
from qp.data.store import read_prices
from qp.data.update import INBOX, MissingDataError, find_in_inbox, update_day
from test_broker_jobs import FakeSource
from test_prices import NEW_HEADER, NEW_ROW, OLD_HEADER, OLD_ROW, write

DAY_OLD = date(2005, 1, 3)
DAY_NEW = date(2026, 12, 7)


def inbox(data: Path) -> Path:
    folder = data / INBOX
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def drop_old(data: Path, name: str = "cm03JAN2005bhav.csv") -> Path:
    return write(inbox(data) / name, OLD_HEADER, OLD_ROW)


def drop_new(data: Path) -> Path:
    name = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv"
    return write(inbox(data) / name, NEW_HEADER, NEW_ROW)


def test_finds_both_layouts_by_date_in_name(tmp_path: Path) -> None:
    old, new = drop_old(tmp_path), drop_new(tmp_path)
    assert find_in_inbox(tmp_path, DAY_OLD) == old
    assert find_in_inbox(tmp_path, DAY_NEW) == new
    assert find_in_inbox(tmp_path, date(2026, 12, 8)) is None


def test_finds_zipped_and_lower_case_names(tmp_path: Path) -> None:
    zipped = inbox(tmp_path) / "cm03jan2005bhav.csv.zip"
    zipped.write_bytes(b"")
    assert find_in_inbox(tmp_path, DAY_OLD) == zipped


def test_two_files_for_one_day_are_refused(tmp_path: Path) -> None:
    drop_old(tmp_path)
    drop_old(tmp_path, "cm03JAN2005bhav.csv.zip")
    with pytest.raises(MissingDataError, match="2 files"):
        find_in_inbox(tmp_path, DAY_OLD)


def test_update_imports_and_clears_the_inbox(tmp_path: Path) -> None:
    source = drop_old(tmp_path)
    assert update_day(tmp_path, DAY_OLD) == 1
    assert not source.exists()
    assert (tmp_path / "raw" / "bhavcopy" / "2005" / source.name).is_file()
    assert read_prices(tmp_path)["date"].to_list() == [DAY_OLD]


def test_update_of_a_stored_day_without_a_file_changes_nothing(tmp_path: Path) -> None:
    drop_old(tmp_path)
    update_day(tmp_path, DAY_OLD)
    assert update_day(tmp_path, DAY_OLD) == 0


def test_missing_file_names_what_to_download(tmp_path: Path) -> None:
    with pytest.raises(MissingDataError, match=r"2026-12-08.*inbox"):
        update_day(tmp_path, date(2026, 12, 8))


def test_a_bad_file_stays_in_the_inbox(tmp_path: Path) -> None:
    bad = write(inbox(tmp_path) / "cm03JAN2005bhav.csv", OLD_HEADER, OLD_ROW.replace("10,", "0,"))
    with pytest.raises(Exception, match="non-positive"):
        update_day(tmp_path, DAY_OLD)
    assert bad.exists()


def test_cli_update(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    drop_old(tmp_path)
    runner = CliRunner()
    first = runner.invoke(cli.app, ["data", "update", "--date", "2005-01-03"])
    assert first.exit_code == 0, first.output
    assert "1 rows added" in first.output
    missing = runner.invoke(cli.app, ["data", "update", "--date", "2005-01-04"])
    assert missing.exit_code == 1
    assert "2005-01-04" in missing.output


def test_daily_run_market_data_step_imports_from_the_inbox(tmp_path: Path) -> None:
    step = next(s for s in default_steps(tmp_path) if s.name == "market_data")
    assert step.run is not None
    with pytest.raises(MissingDataError):
        step.run(DAY_NEW)
    drop_new(tmp_path)
    step.run(DAY_NEW)
    assert read_prices(tmp_path)["date"].to_list() == [DAY_NEW]


def market_data_step(data: Path, broker: BrokerFactory) -> Callable[[date], None]:
    steps = default_steps(
        data,
        sessions_through=lambda day: [day, day + timedelta(days=1)],
        broker=broker,
        etfs=["NIFTYBEES"],
        now=lambda: datetime(2026, 12, 9, 19, 30, tzinfo=IST),
    )
    run = next(s for s in steps if s.name == "market_data").run
    assert run is not None
    return run


def test_market_data_falls_back_to_smartapi_for_all_pending_sessions(tmp_path: Path) -> None:
    name = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv"
    etf_row = NEW_ROW.replace(",AAA,", ",NIFTYBEES,")
    write(inbox(tmp_path) / name, NEW_HEADER, NEW_ROW, etf_row)
    update_day(tmp_path, DAY_NEW)  # picks the daily symbols and anchors both of them
    source = FakeSource()
    run = market_data_step(tmp_path, lambda: (source, {"AAA": "1", "NIFTYBEES": "3"}))
    run(date(2026, 12, 8))
    assert sorted(token for token, _, _ in source.calls) == ["1", "3"]
    assert read_broker_prices(tmp_path)["date"].unique().sort().to_list() == [
        date(2026, 12, 8),
        date(2026, 12, 9),
    ]


def test_market_data_without_any_source_names_both_fixes(tmp_path: Path) -> None:
    def unavailable() -> tuple[FakeSource, dict[str, str]]:
        raise SmartApiError("not set: SMARTAPI_API_KEY")

    with pytest.raises(MissingDataError, match=r"inbox.*SMARTAPI_API_KEY"):
        market_data_step(tmp_path, unavailable)(date(2026, 12, 8))
