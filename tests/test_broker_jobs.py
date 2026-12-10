"""Daily SmartAPI fallback for the market_data step, and its guards against adjusted history.

A fake candle source stands in for SmartAPI. Prices are made up. Tests marked `leakage` cover
the ways a SmartAPI candle could be stored when it was not the price traded on its date.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest

from qp.data import broker_jobs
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
    # ETFs first, then by traded value: the order the time budget fetches them in
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=1, on_or_before=TUE) == ["NIFTYBEES", "BBB"]
    assert daily_symbols(tmp_path, ["NIFTYBEES"], top_n=5, on_or_before=TUE) == [
        "NIFTYBEES",
        "BBB",
        "AAA",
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
@pytest.mark.parametrize(
    "fetched_at",
    [FETCHED, datetime(2026, 12, 10, 7, 30, tzinfo=IST)],  # evening run, and the 07:30 run
)
def test_a_restated_anchor_stores_nothing_for_that_symbol(
    tmp_path: Path, fetched_at: datetime
) -> None:
    seed_bhavcopy(tmp_path, tmp_path)  # AAA 21.00 on MON, as traded
    source = FakeSource(ex_date=WED, ratio=2.0)
    report = fetch(tmp_path, source, ["AAA"], [TUE, WED], fetched_at, min_coverage=0)
    assert read_broker_prices(tmp_path).is_empty()  # the adjustment is live: trust nothing
    assert report.restated == {"AAA": pytest.approx(2.0)}
    assert report.dropped == {"AAA": [TUE, WED]}


@pytest.mark.leakage
def test_without_an_anchor_nothing_is_stored(tmp_path: Path) -> None:
    report = fetch(tmp_path, FakeSource(), ["AAA"], [TUE, WED], FETCHED, min_coverage=0)
    assert read_broker_prices(tmp_path).is_empty()
    assert report.dropped == {"AAA": [TUE, WED]}


@pytest.mark.leakage
def test_an_old_anchor_is_not_used_and_the_request_stays_short(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)  # MON
    later = [date(2026, 12, 28), date(2026, 12, 29)]
    source = FakeSource()
    report = fetch(
        tmp_path,
        source,
        ["AAA"],
        later,
        datetime(2026, 12, 29, 19, 30, tzinfo=IST),
        min_coverage=0,
    )
    assert source.calls == [("1", later[0], later[1])]
    assert report.dropped == {"AAA": later}


def test_one_symbol_failing_does_not_stop_the_others(tmp_path: Path) -> None:
    class Flaky(FakeSource):
        def daily_candles(self, ident: str, start: date, end: date) -> list[list[Any]]:
            if ident == "2":
                raise SmartApiError("HTTP 403")
            return super().daily_candles(ident, start, end)

    seed_bhavcopy(tmp_path, tmp_path)
    report = fetch(tmp_path, Flaky(), ["AAA", "BBB"], [TUE], FETCHED, min_coverage=0)
    assert read_broker_prices(tmp_path)["symbol"].to_list() == ["AAA"]
    assert "BBB" in report.failed


@pytest.mark.leakage
def test_candles_fetched_before_the_close_is_final_are_deferred_not_stored(
    tmp_path: Path,
) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    early = datetime(2026, 12, 9, 17, 0, tzinfo=IST)  # WED's close may not be final yet
    report = fetch(tmp_path, FakeSource(), ["AAA"], [TUE, WED], early, min_coverage=0)
    assert read_broker_prices(tmp_path)["date"].to_list() == [TUE]
    assert report.deferred == [WED]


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


def test_symbols_are_fetched_in_the_given_order(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    source = FakeSource()
    fetch(tmp_path, source, ["BBB", "AAA"], [TUE], FETCHED)
    assert [token for token, _, _ in source.calls] == ["2", "1"]


def test_the_time_budget_stops_new_requests_and_keeps_what_was_fetched(tmp_path: Path) -> None:
    seed_bhavcopy(tmp_path, tmp_path)
    ticks = iter([0.0, 0.0, 10_000.0, 10_000.0])  # start, before AAA, before BBB: over budget
    source = FakeSource()
    report = fetch_broker_sessions(
        tmp_path,
        source,
        TOKENS,
        ["AAA", "BBB"],
        [TUE],
        now=lambda: FETCHED,
        min_coverage=0,
        clock=lambda: next(ticks),
    )
    assert [token for token, _, _ in source.calls] == ["1"]
    assert read_broker_prices(tmp_path)["symbol"].to_list() == ["AAA"]
    assert "time budget" in report.failed["BBB"]


def test_repeated_failures_stop_the_fetch(tmp_path: Path) -> None:
    class Blocked(FakeSource):
        def daily_candles(self, ident: str, start: date, end: date) -> list[list[Any]]:
            self.calls.append((ident, start, end))
            raise SmartApiError("HTTP 403")

    symbols = [f"S{n}" for n in range(20)]
    tokens = {s: str(n) for n, s in enumerate(symbols)}
    source = Blocked()
    report = fetch_broker_sessions(
        tmp_path, source, tokens, symbols, [TUE], now=lambda: FETCHED, min_coverage=0
    )
    assert len(source.calls) == broker_jobs.MAX_CONSECUTIVE_FAILURES
    assert len(report.failed) == len(symbols)
