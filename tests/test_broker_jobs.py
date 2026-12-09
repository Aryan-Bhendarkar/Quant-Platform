"""Daily SmartAPI fallback for the market_data step.

A fake candle source stands in for SmartAPI. Prices are made up.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest

from qp.data.broker_jobs import daily_symbols, fetch_broker_sessions
from qp.data.smartapi import SmartApiError, read_broker_prices
from qp.data.store import import_file
from qp.data.update import MissingDataError
from test_prices import NEW_HEADER, NEW_ROW, write

TOKENS = {"AAA": "1", "BBB": "2", "NIFTYBEES": "3", "LIQUIDBEES": "4"}
TUE, WED = date(2026, 12, 8), date(2026, 12, 9)
FETCHED = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)  # 19:30 IST, the evening run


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
        tmp_path, source, TOKENS, ["AAA", "NIFTYBEES"], sessions=[TUE, WED], now=lambda: FETCHED
    )
    assert added == 4
    assert sorted(token for token, _, _ in source.calls) == ["1", "3"]
    assert {(s, e) for _, s, e in source.calls} == {(TUE, WED)}


def test_already_fetched_sessions_make_no_calls(tmp_path: Path) -> None:
    fetch_broker_sessions(
        tmp_path, FakeSource(), TOKENS, ["AAA"], sessions=[TUE], now=lambda: FETCHED
    )
    again = FakeSource()
    assert (
        fetch_broker_sessions(tmp_path, again, TOKENS, ["AAA"], sessions=[TUE], now=lambda: FETCHED)
        == 0
    )
    assert again.calls == []


def test_thin_coverage_fails_the_session(tmp_path: Path) -> None:
    with pytest.raises(MissingDataError, match="1 of 2"):
        fetch_broker_sessions(
            tmp_path,
            FakeSource(skip={"2"}),
            TOKENS,
            ["AAA", "BBB"],
            sessions=[TUE],
            now=lambda: FETCHED,
        )


def test_a_late_catch_up_is_refused_because_history_is_adjusted(tmp_path: Path) -> None:
    late = datetime(2027, 1, 15, 14, 0, tzinfo=UTC)
    with pytest.raises(SmartApiError, match="split-adjusted"):
        fetch_broker_sessions(tmp_path, FakeSource(), TOKENS, ["AAA"], [TUE], now=lambda: late)
    assert read_broker_prices(tmp_path).is_empty()
