"""Daily SmartAPI fallback for the market_data step, and the resumable history backfill.

A fake candle source stands in for SmartAPI. Prices are made up.
"""

from datetime import date, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest

from qp.data import broker_jobs
from qp.data.broker_jobs import backfill, daily_symbols, fetch_broker_sessions
from qp.data.smartapi import read_broker_prices
from qp.data.store import import_file
from qp.data.update import MissingDataError
from test_prices import NEW_HEADER, NEW_ROW, write

TOKENS = {"AAA": "1", "BBB": "2", "NIFTYBEES": "3", "LIQUIDBEES": "4"}
MON, TUE, WED = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)


class FakeSource:
    """Returns one weekday candle per day in the requested range."""

    def __init__(self, skip: set[str] | None = None) -> None:
        self.calls: list[tuple[str, date, date]] = []
        self.skip = skip or set()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None

    def daily_candles(self, token: str, start: date, end: date) -> list[list[Any]]:
        self.calls.append((token, start, end))
        if token in self.skip:
            return []
        day, rows = start, []
        while day <= end:
            if day.weekday() < 5:
                rows.append([f"{day.isoformat()}T00:00:00+05:30", 10.0, 11.0, 9.0, 10.5, 100])
            day += timedelta(days=1)
        return rows


def seed_bhavcopy(data: Path, tmp: Path) -> None:
    rows = [
        NEW_ROW,
        NEW_ROW.replace(",AAA,", ",BBB,").replace("10500.00", "99999.00"),
        NEW_ROW.replace(",AAA,EQ,", ",CCC,BE,"),
    ]
    import_file(write(tmp / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv", NEW_HEADER, *rows), data)


def test_daily_symbols_are_top_traded_eq_stocks_plus_etfs(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=1) == ["BBB", "NIFTYBEES"]
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=5) == ["AAA", "BBB", "NIFTYBEES"]


def test_daily_symbols_need_some_stored_prices(tmp_path: Path) -> None:
    with pytest.raises(MissingDataError, match="no stored prices"):
        daily_symbols(tmp_path, ["NIFTYBEES"])


def test_one_call_per_symbol_covers_all_pending_sessions(tmp_path: Path) -> None:
    source = FakeSource()
    added = fetch_broker_sessions(
        tmp_path, source, TOKENS, ["AAA", "NIFTYBEES"], sessions=[TUE, WED]
    )
    assert added == 4
    assert sorted(token for token, _, _ in source.calls) == ["1", "3"]
    assert {(s, e) for _, s, e in source.calls} == {(TUE, WED)}


def test_already_fetched_sessions_make_no_calls(tmp_path: Path) -> None:
    fetch_broker_sessions(tmp_path, FakeSource(), TOKENS, ["AAA"], sessions=[TUE])
    again = FakeSource()
    assert fetch_broker_sessions(tmp_path, again, TOKENS, ["AAA"], sessions=[TUE]) == 0
    assert again.calls == []


def test_thin_coverage_fails_the_session(tmp_path: Path) -> None:
    with pytest.raises(MissingDataError, match="1 of 2"):
        fetch_broker_sessions(
            tmp_path, FakeSource(skip={"2"}), TOKENS, ["AAA", "BBB"], sessions=[TUE]
        )


def test_backfill_chunks_long_ranges_and_resumes(tmp_path: Path) -> None:
    start, end = date(2010, 1, 1), date(2016, 12, 31)
    source = FakeSource()
    report = backfill(tmp_path, source, TOKENS, ["AAA", "ZZZ"], start=start, end=end, batch=1)
    assert report.unknown == ["ZZZ"]
    assert len(source.calls) == 2  # 2,557 days in two chunks of at most 2,000
    assert all((e - s).days + 1 <= broker_jobs.MAX_DAYS for _, s, e in source.calls)
    stored = read_broker_prices(tmp_path)
    assert stored["date"].min() == date(2010, 1, 1)
    assert stored["date"].max() == date(2016, 12, 30)

    resumed = FakeSource()
    backfill(tmp_path, resumed, TOKENS, ["AAA"], start=start, end=end, batch=1)
    assert resumed.calls == []


def test_backfill_progress_is_saved_only_after_the_rows_are_stored(tmp_path: Path) -> None:
    class Failing(FakeSource):
        def daily_candles(self, ident: str, start: date, end: date) -> list[list[Any]]:
            if ident == "2":
                raise RuntimeError("network down")
            return super().daily_candles(ident, start, end)

    with pytest.raises(RuntimeError):
        backfill(tmp_path, Failing(), TOKENS, ["AAA", "BBB"], start=MON, end=WED, batch=10)
    retry = FakeSource()
    backfill(tmp_path, retry, TOKENS, ["AAA", "BBB"], start=MON, end=WED, batch=10)
    assert sorted(token for token, _, _ in retry.calls) == ["1", "2"]
