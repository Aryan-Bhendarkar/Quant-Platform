"""Daily SmartAPI fallback for the market_data step, and its guards against adjusted history.

A fake candle source stands in for SmartAPI. Prices are made up. Tests marked `leakage` cover
the ways a SmartAPI candle could be stored when it was not the price traded on its date.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest

from qp.data.broker_jobs import FetchReport, daily_symbols, fetch_broker_sessions
from qp.data.calendar import IST
from qp.data.smartapi import SmartApiError, read_broker_prices
from qp.data.store import import_file
from qp.data.update import MissingDataError
from test_prices import NEW_HEADER, NEW_ROW, write

TOKENS = {"AAA": "1", "BBB": "2", "NIFTYBEES": "3", "LIQUIDBEES": "4"}
MON, TUE, WED = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)
FETCHED = datetime(2026, 12, 9, 19, 30, tzinfo=IST)  # the evening run after WED
BHAV_NAME = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv"


class FakeSource:
    """One weekday candle per day; close 21.00 and volume 500 (AAA's bhavcopy row on MON).

    `ex_date`/`ratio` imitate SmartAPI after a split: days before the ex-date come back divided by
    `ratio` (volume multiplied), as SmartAPI serves history once the split is effective.
    """

    def __init__(
        self, skip: set[str] | None = None, ex_date: date | None = None, ratio: float = 1.0
    ) -> None:
        self.calls: list[tuple[str, date, date]] = []
        self.skip = skip or set()
        self.ex_date, self.ratio = ex_date, ratio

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
                factor = self.ratio if self.ex_date and day < self.ex_date else 1.0
                close, volume = 21.0 / factor, round(500 * factor)
                rows.append(
                    [f"{day}T00:00:00+05:30", close, close * 1.01, close * 0.99, close, volume]
                )
            day += timedelta(days=1)
        return rows


def seed_bhavcopy(data: Path, tmp: Path) -> None:
    """MON bhavcopy: AAA close 21.00 volume 500 and turnover 10,500; BBB turnover 99,999; CCC BE."""
    rows = [
        NEW_ROW,
        NEW_ROW.replace(",AAA,", ",BBB,").replace("10500.00", "99999.00"),
        NEW_ROW.replace(",AAA,EQ,", ",CCC,BE,"),
    ]
    import_file(write(tmp / BHAV_NAME, NEW_HEADER, *rows), data)


def fetch(
    data: Path,
    source: FakeSource,
    symbols: list[str],
    sessions: list[date],
    at: datetime,
    *,
    min_coverage: float = 0.9,
) -> FetchReport:
    return fetch_broker_sessions(
        data, source, TOKENS, symbols, sessions, now=lambda: at, min_coverage=min_coverage
    )


def test_daily_symbols_are_top_traded_eq_stocks_plus_etfs(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=1, on_or_before=TUE) == ["BBB", "NIFTYBEES"]
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=5, on_or_before=TUE) == [
        "AAA",
        "BBB",
        "NIFTYBEES",
    ]


@pytest.mark.leakage
def test_daily_symbols_never_use_a_later_bhavcopy(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    with pytest.raises(MissingDataError, match="on or before 2026-12-04"):
        daily_symbols(tmp_path, ["NIFTYBEES"], on_or_before=date(2026, 12, 4))


def test_one_call_per_symbol_from_the_anchor_to_the_last_session(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    source = FakeSource()
    report = fetch(tmp_path, source, ["AAA", "BBB"], [TUE, WED], FETCHED)
    assert report.added == 4
    assert report.restated == {}
    assert sorted(source.calls) == [("1", MON, WED), ("2", MON, WED)]


def test_already_fetched_sessions_make_no_calls(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    fetch(tmp_path, FakeSource(), ["AAA"], [TUE], FETCHED)
    again = FakeSource()
    assert fetch(tmp_path, again, ["AAA"], [TUE], FETCHED).added == 0
    assert again.calls == []


@pytest.mark.leakage
def test_a_split_inside_the_catch_up_window_keeps_only_the_newest_session(
    tmp_path: Path,
) -> None:
    seed_bhavcopy(tmp_path, tmp_path)  # AAA 21.00 on MON, as traded
    report = fetch(
        tmp_path, FakeSource(ex_date=WED, ratio=2.0), ["AAA"], [TUE, WED], FETCHED, min_coverage=0
    )
    stored = read_broker_prices(tmp_path)
    assert stored["date"].to_list() == [WED]  # TUE came back halved: not stored
    assert report.restated == {"AAA": pytest.approx(2.0)}
    assert report.dropped == {"AAA": [TUE]}


@pytest.mark.leakage
def test_after_the_next_open_even_the_newest_session_is_refused(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    next_morning = datetime(2026, 12, 10, 9, 20, tzinfo=IST)
    with pytest.raises(MissingDataError, match="0 of 1"):
        fetch(tmp_path, FakeSource(ex_date=WED, ratio=2.0), ["AAA"], [TUE, WED], next_morning)
    assert read_broker_prices(tmp_path).is_empty()


@pytest.mark.leakage
def test_without_an_anchor_only_the_newest_session_is_kept(tmp_path: Path) -> None:
    report = fetch(tmp_path, FakeSource(), ["AAA"], [TUE, WED], FETCHED, min_coverage=0)
    assert read_broker_prices(tmp_path)["date"].to_list() == [WED]
    assert report.dropped == {"AAA": [TUE]}


def test_coverage_counts_symbols_with_no_token(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    with pytest.raises(MissingDataError, match="1 of 2"):
        fetch(tmp_path, FakeSource(), ["AAA", "ZZZ"], [TUE], FETCHED)


def test_thin_coverage_fails_the_session(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    with pytest.raises(MissingDataError, match="1 of 2"):
        fetch(tmp_path, FakeSource(skip={"2"}), ["AAA", "BBB"], [TUE], FETCHED)


@pytest.mark.leakage
def test_a_late_catch_up_is_refused_because_history_is_adjusted(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    late = datetime(2027, 1, 15, 19, 30, tzinfo=IST)
    with pytest.raises(SmartApiError, match="split-adjusted"):
        fetch(tmp_path, FakeSource(), ["AAA"], [TUE], late)
    assert read_broker_prices(tmp_path).is_empty()


def test_rows_carry_the_fetch_time(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    fetch(tmp_path, FakeSource(), ["AAA"], [TUE], FETCHED)
    assert read_broker_prices(tmp_path)["fetched_at"].to_list() == [FETCHED.astimezone(UTC)]
