"""A halt takes the strategy's resting orders with it, and the exits can still go (P1-09 review)."""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from pathlib import Path

import pytest
from exec_helpers import (
    ALL,
    CASH,
    COSTS,
    SAFE,
    STOCKS,
    TRADE,
    Book,
    bar,
    buys,
    evening,
    market,
    session,
)

from qp.data.calendar import NseCalendar
from qp.execution.oms import Oms
from qp.execution.paper import PaperAdapter
from qp.execution.types import AdapterRejected, Intent, SentOrder
from qp.risk.killswitch import KillSwitchError

ATR = {s: 2.0 for s in ALL}
NEXT = date(2026, 12, 29)
AFTER = date(2026, 12, 30)


class Failing(PaperAdapter):
    """Takes `good` orders, then rejects every one until `good` is raised."""

    good = 0
    tried = 0

    def send(self, order: SentOrder) -> None:
        Failing.tried += 1
        if Failing.tried > Failing.good:
            raise AdapterRejected("margin")
        super().send(order)


def failing(tmp_path: Path, good: int) -> Book:
    Failing.good, Failing.tried = good, 0
    return Book(tmp_path, adapter=lambda f: Failing(f / "broker.json", CASH, COSTS))


def resting(book: Book) -> list[str]:
    """Client ids the broker still holds."""
    return [o.client_id for o in book.oms.orders() if book.adapter.lookup(o.client_id)]


def test_the_third_reject_cancels_what_was_already_accepted(tmp_path: Path) -> None:
    book = failing(tmp_path, good=5)
    results = book.oms.submit(buys(STOCKS[:16]), market())
    statuses = [r.status for r in results]
    assert (statuses.count("cancelled"), statuses.count("error"), statuses.count("refused")) == (
        5,
        3,
        8,
    )
    assert resting(book) == []
    report = book.oms.settle(session(), atr=ATR)
    assert report.fills == ()
    assert book.oms.positions() == {}


@pytest.mark.parametrize("submit_again", [True, False], ids=["submit", "settle only"])
def test_an_outside_halt_stops_resting_buys_from_filling(
    tmp_path: Path, submit_again: bool
) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    book.kill.trip("manual", "ui", now=book.clock())
    if submit_again:
        book.oms.submit([], market())
    report = book.oms.settle(session(), atr=ATR)
    assert {f.symbol for f in report.fills} <= {SAFE}
    assert not set(book.oms.positions()) & set(STOCKS)
    assert {o.status for o in book.oms.orders() if o.origin == "strategy"} == {"cancelled"}
    assert report.mismatches == ()


def test_an_outside_halt_cancels_a_resting_buy_beside_holdings(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    (bought,) = book.oms.submit([Intent("S16", "buy", 50)], market(last, trade))
    assert bought.status == "open"
    book.kill.trip("manual", "ui", now=book.clock())
    book.oms.submit([], market(last, trade))
    assert book.adapter.lookup(bought.client_id) is None


def test_the_kill_call_and_a_failed_trip_both_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())

    def broken(*_: object, **__: object) -> None:
        raise KillSwitchError("DO NOT TRADE")

    monkeypatch.setattr(book.kill, "trip", broken)
    with pytest.raises(KillSwitchError):
        book.oms.kill("manual", "owner", market())
    assert resting(book) == []
    assert book.oms.settle(session(), atr=ATR).fills == ()


def test_a_fill_the_broker_made_before_the_halt_is_still_booked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    book.adapter.execute(session())  # filled, but the run died before recording it
    book.kill.trip("manual", "ui", now=book.clock())
    report = book.oms.settle(session(), atr=ATR)
    assert len(report.fills) == 16
    assert report.mismatches == ()
    assert book.oms.positions() == book.adapter.positions()


def error_halt_with_holdings(tmp_path: Path) -> Book:
    """16 names held, then three sells rejected: halted by order_errors."""
    book = failing(tmp_path, good=16)
    book.filled()
    last, trade = book.next_day()
    book.oms.submit([Intent(s, "sell", 100) for s in STOCKS[:4]], market(last, trade))
    assert "order_errors" in book.kill.status().reason
    return book


def exits_wanted(book: Book) -> None:
    """Order errors only freeze (fix 9): a person's halt on top asks for the exits."""
    book.kill.trip("manual", "sell it", now=book.clock())


def test_after_an_order_error_halt_the_same_run_sends_nothing_more(tmp_path: Path) -> None:
    book = error_halt_with_holdings(tmp_path)
    Failing.good = 1000
    tried = Failing.tried
    book.oms.submit([], market(*book.next_day()))
    assert Failing.tried == tried


def test_a_later_run_sends_the_exits_after_an_order_error_halt(tmp_path: Path) -> None:
    book = error_halt_with_holdings(tmp_path)
    exits_wanted(book)
    Failing.good = 1000  # the broker is well again
    book.oms.settle(session(TRADE + timedelta(days=1)), atr=ATR)
    book.clock.now = evening(NEXT)
    book.reopen()
    book.oms.submit([], market(NEXT, AFTER))
    exits = [o for o in book.oms.orders() if o.trade_date == AFTER]
    assert {o.symbol for o in exits} == {*STOCKS[:16], SAFE}
    assert {(o.origin, o.status) for o in exits} == {("kill_switch", "open")}
    book.oms.settle(session(AFTER), atr=ATR)
    assert set(book.oms.positions()) == {SAFE}


def test_failing_exits_are_retried_each_run_a_bounded_number_of_times(tmp_path: Path) -> None:
    book = error_halt_with_holdings(tmp_path)
    exits_wanted(book)
    book.oms.settle(session(NEXT), atr=ATR)
    days = [NEXT, AFTER, date(2026, 12, 31)]
    for last, trade in itertools.pairwise(days):
        book.clock.now = evening(last)
        book.reopen()
        tried = Failing.tried
        book.oms.submit([], market(last, trade))
        book.oms.submit([], market(last, trade))
        assert Failing.tried - tried == 6  # 3 failed orders, each at 5% and then 2%
        book.oms.settle(session(trade), atr=ATR)


def test_a_crash_before_the_error_halt_is_saved_does_not_lose_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = failing(tmp_path, good=0)

    def die(*_: object, **__: object) -> None:
        raise RuntimeError("power cut")

    monkeypatch.setattr(book.kill, "trip", die)
    with pytest.raises(RuntimeError):
        book.oms.submit(buys(STOCKS[:16]), market())
    monkeypatch.undo()
    assert not book.kill.status().halted
    Failing.good = 1000
    book.reopen()
    results = book.oms.submit(buys(STOCKS[:16]), market())
    assert "order_errors" in book.kill.status().reason
    assert {r.status for r in results} == {"refused"}


def test_a_skipped_session_is_not_settled(tmp_path: Path) -> None:
    calendar = NseCalendar.load()
    book = Book(tmp_path)
    book.filled()
    oms = Oms(
        tmp_path / "state.duckdb",
        book.adapter,
        book.kill,
        book.oms.config,
        COSTS,
        mode="paper",
        algo_tag="x",
        initial_cash=CASH,
        alert=book.alerts.append,
        previous_session=calendar.previous_session,
        clock=book.clock,
    )
    with pytest.raises(ValueError, match="2026-12-29"):
        oms.settle(session(AFTER), atr=ATR)
    assert AFTER.isoformat() not in book.adapter._state["sessions"]
    oms.settle(session(NEXT, bars={"S00": bar("S00")}), atr=ATR)
    oms.settle(session(AFTER), atr=ATR)
