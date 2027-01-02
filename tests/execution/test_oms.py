"""The OMS: one path for orders, idempotent, fail closed (P1-09)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from exec_helpers import (
    ALL,
    CASH,
    CONFIG,
    COSTS,
    LAST,
    SAFE,
    STOCKS,
    TRADE,
    Book,
    D,
    bar,
    buys,
    checked,
    evening,
    market,
    restart,
    session,
    started_switch,
)

from qp.execution.journal import OrderRecord
from qp.execution.oms import Oms, SessionReport
from qp.execution.paper import PaperAdapter
from qp.execution.types import (
    AdapterRejected,
    AdapterUnknown,
    CloseCheck,
    Intent,
    Quote,
    SentOrder,
    SessionData,
)
from qp.risk.killswitch import KillSwitch, KillSwitchError

ATR = {s: 2.0 for s in ALL}
NEXT = date(2026, 12, 29)


def outcome(results: list[Any], symbol: str) -> Any:
    (found,) = [r for r in results if r.symbol == symbol]
    return found


def test_an_approved_order_carries_the_tag_and_a_limit_inside_the_band(tmp_path: Path) -> None:
    book = Book(tmp_path)
    results = book.oms.submit(buys(STOCKS[:16]), market())
    assert {r.status for r in results} == {"open"}
    sent = book.adapter.lookup(results[0].client_id)
    assert sent is not None
    assert sent.tag == "qp-test"
    assert sent.limit_price == D("102.00")


def test_a_limit_outside_the_band_is_refused_by_the_gate(tmp_path: Path) -> None:
    book = Book(tmp_path)
    intents = [*buys(STOCKS[:15]), Intent("S15", "buy", 100, limit_price=D("102.01"))]
    result = outcome(book.oms.submit(intents, market()), "S15")
    assert result.status == "refused"
    assert "price_outside_band" in result.reasons


def test_a_retry_sends_nothing_twice(tmp_path: Path) -> None:
    book = Book(tmp_path)
    first = book.oms.submit(buys(STOCKS[:16]), market())
    book.reopen()
    again = book.oms.submit(buys(STOCKS[:16], 120), market())  # even with a new quantity
    assert [r.client_id for r in again] == [r.client_id for r in first]
    assert {r.status for r in again} == {"open"}
    book.oms.settle(session(), atr=ATR)
    assert book.adapter.positions() == {s: 100 for s in STOCKS[:16]}
    assert {r.status for r in book.oms.submit(buys(STOCKS[:16]), market())} == {"filled"}


class Crashing(PaperAdapter):
    """Dies right after the broker has taken the order."""

    crash = True

    def send(self, order: SentOrder) -> None:
        super().send(order)
        if Crashing.crash:
            Crashing.crash = False
            raise RuntimeError("power cut")


def test_a_crash_between_send_and_record_does_not_send_again(tmp_path: Path) -> None:
    Crashing.crash = True
    book = Book(tmp_path, adapter=lambda f: Crashing(f / "broker.json", CASH, COSTS))
    with pytest.raises(RuntimeError):
        book.oms.submit(buys(STOCKS[:16]), market())
    book.reopen()
    results = book.oms.submit(buys(STOCKS[:16]), market())
    assert {r.status for r in results} == {"open"}
    book.oms.settle(session(), atr=ATR)
    assert book.adapter.positions() == {s: 100 for s in STOCKS[:16]}
    assert book.oms.reconcile() == ()


class Lost(PaperAdapter):
    """A broker that may or may not have the order, and cannot say."""

    dedupes_client_ids = False
    sends = 0

    def send(self, order: SentOrder) -> None:
        Lost.sends += 1
        raise AdapterUnknown("timed out")

    def lookup(self, client_id: str) -> SentOrder | None:
        return None


def test_an_order_in_doubt_is_never_sent_again(tmp_path: Path) -> None:
    Lost.sends = 0
    book = Book(tmp_path, adapter=lambda f: Lost(f / "broker.json", CASH, COSTS))
    book.oms.submit([Intent(SAFE, "buy", 10)], market())
    (result,) = book.oms.submit([Intent(SAFE, "buy", 10)], market())
    assert Lost.sends == 1
    assert result.status == "pending"


class Refusing(PaperAdapter):
    def send(self, order: SentOrder) -> None:
        raise AdapterRejected("margin")


def test_repeated_order_errors_trip_the_kill_switch_and_stop_sending(tmp_path: Path) -> None:
    book = Book(tmp_path, adapter=lambda f: Refusing(f / "broker.json", CASH, COSTS))
    results = book.oms.submit(buys(STOCKS[:16]), market())
    assert [r.status for r in results].count("error") == 3
    assert book.kill.status().halted
    assert "order_errors" in book.kill.status().reason


class Halved(PaperAdapter):
    """A broker that fills half of every order."""

    def send(self, order: SentOrder) -> None:
        super().send(replace(order, quantity=order.quantity // 2))


def test_a_partial_fill_is_booked_as_it_happened(tmp_path: Path) -> None:
    book = Book(tmp_path, adapter=lambda f: Halved(f / "broker.json", CASH, COSTS))
    book.oms.submit(buys(STOCKS[:16]), market())
    report = book.oms.settle(session(), atr=ATR)
    assert {(o.status, o.quantity, o.filled_quantity) for o in book.oms.orders()} == {
        ("partial", 100, 50)
    }
    assert report.mismatches == ()
    assert book.oms.positions() == book.adapter.positions()
    assert book.adapter.stops()["S00"].quantity == 50


def test_shortfall_is_recorded_for_every_fill_and_order(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    for order in book.oms.orders():
        assert order.decision_close == D(100)
        assert order.shortfall_bps == D(15)  # 15 bps of slippage, open = close


def test_an_unfilled_limit_order_keeps_its_decision_close(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    report = book.oms.settle(session(bars={"S00": bar("S00", "103")}), atr=ATR)
    assert report.expired["qp-20261228-B-S-S00"] == "limit_not_reached"
    order = next(o for o in book.oms.orders() if o.symbol == "S00")
    assert (order.status, order.decision_close, order.shortfall_bps) == ("expired", D(100), None)


def test_two_sells_of_one_isin_pay_the_dp_charge_once(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    intents = [Intent("S00", "sell", 40), Intent("S01", "sell", 40)]
    book.oms.submit(intents, market(last, trade))
    # S00 also gaps through its stop: a second sell of the same ISIN that day
    report = book.oms.settle(session(trade, bars={"S00": bar("S00", "99", "50")}), atr=ATR)
    sells = [f for f in report.fills if f.side == "sell"]
    assert sorted(f.symbol for f in sells) == ["S00", "S00", "S01"]
    assert report.dp_charge == D("47.20")
    assert report.mismatches == ()
    assert book.oms.positions()["S01"] == 60
    assert "S00" not in book.oms.positions()


def test_a_stop_and_an_exit_on_one_day_sell_once(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.oms.submit([Intent("S00", "sell", 100)], market(last, trade))
    report = book.oms.settle(session(trade, bars={"S00": bar("S00", "99", "70")}), atr=ATR)
    assert [f.quantity for f in report.fills] == [100]
    assert "S00" not in book.adapter.positions()
    assert "S00" not in book.adapter.stops()
    assert report.mismatches == ()


class DoubleSell(PaperAdapter):
    """A broker on which the resting stop and the exit order both filled."""

    def execute(self, data: Any) -> Any:
        result = super().execute(data)
        sells = [f for f in result.fills if f.side == "sell"]
        extra = tuple(
            replace(f, fill_id=f"gtt-{f.fill_id}", client_id=f"gtt-{data.session}-{f.symbol}")
            for f in sells
        )
        return replace(result, fills=result.fills + extra)


def test_a_stop_and_an_exit_both_filling_trips_reconciliation(tmp_path: Path) -> None:
    book = Book(tmp_path, adapter=lambda f: DoubleSell(f / "broker.json", CASH, COSTS))
    book.filled()
    last, trade = book.next_day()
    book.oms.submit([Intent("S00", "sell", 100)], market(last, trade))
    report = book.oms.settle(session(trade), atr=ATR)
    assert report.mismatches
    assert book.kill.status().halted
    assert any("reconcil" in a.lower() for a in book.alerts)


class Drifted(PaperAdapter):
    drift = False

    def positions(self) -> dict[str, int]:
        held = super().positions()
        if Drifted.drift and held:
            first = sorted(held)[0]
            held[first] -= 1
        return held


def test_a_position_mismatch_trips_the_kill_switch_and_blocks_orders(tmp_path: Path) -> None:
    Drifted.drift = False
    book = Book(tmp_path, adapter=lambda f: Drifted(f / "broker.json", CASH, COSTS))
    book.filled()
    Drifted.drift = True
    last, trade = book.next_day()
    (result,) = book.oms.submit([Intent("S01", "sell", 10)], market(last, trade))
    assert result.status == "refused"
    assert result.reasons == ("kill_switch_halted",)
    assert book.oms.gate_state(market(last, trade)).reconciled is False
    assert "reconciliation_mismatch" in book.kill.status().reason


def test_a_resting_disaster_stop_does_not_block_the_exit(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    assert book.adapter.stops()["S00"].quantity == 100
    last, trade = book.next_day()
    state = book.oms.gate_state(market(last, trade))
    assert state.open_orders == ()
    (result,) = book.oms.submit([Intent("S00", "sell", 100)], market(last, trade))
    assert (result.status, result.quantity) == ("open", 100)


@pytest.mark.parametrize(
    "check",
    [
        checked(LAST, ALL, {"S00": "not the official bhavcopy close and not confirmed"}),
        checked(LAST, ALL, {s: "the session is suspect" for s in ALL}),
        checked(LAST, ALL, {"S00": "no stored EQ close"}),
        checked(LAST, [s for s in ALL if s != "S00"]),  # never asked
        checked(date(2026, 12, 23), ALL),  # asked about another session
    ],
)
def test_an_unverified_close_gets_no_order(tmp_path: Path, check: CloseCheck) -> None:
    book = Book(tmp_path)
    result = outcome(book.oms.submit(buys(STOCKS[:17]), market(check=check)), "S00")
    assert result.status == "refused"
    assert any(r.startswith("unverified_close") for r in result.reasons)
    assert book.adapter.lookup(result.client_id) is None


def test_a_fill_on_an_unverified_session_is_flagged_and_alerted(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    bad = checked(TRADE, ALL, {"S00": "not confirmed"})
    report = book.oms.settle(session(check=bad), atr=ATR)
    assert any("S00" in line for line in report.unverified)
    assert any("unverified" in a.lower() for a in book.alerts)


def test_a_settlement_can_be_run_twice(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    first = book.oms.settle(session(), atr=ATR)
    book.reopen()
    assert book.oms.settle(session(), atr=ATR) == first
    assert book.oms.positions() == book.adapter.positions()


def test_a_crash_while_recording_a_settlement_is_recovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())

    def die(*_: object) -> None:
        raise RuntimeError("power cut")

    monkeypatch.setattr(type(book.oms), "_record_stops", die)
    with pytest.raises(RuntimeError):
        book.oms.settle(session(), atr=ATR)
    monkeypatch.undo()
    book.reopen()
    assert book.oms.positions() == {}  # nothing half recorded
    report = book.oms.settle(session(), atr=ATR)
    assert report.mismatches == ()
    assert len(report.fills) == 16


def test_a_split_rescales_the_position_and_the_stop(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    before = book.adapter.stops()["S00"].trigger
    split = bar("S00", "50", ratio=D(2))
    report = book.oms.settle(session(date(2026, 12, 29), bars={"S00": split}), atr=ATR)
    assert book.oms.positions()["S00"] == 200
    assert book.adapter.stops()["S00"].trigger == pytest.approx(before / 2)
    assert report.fills == ()  # the halved price is not a stop hit
    assert report.mismatches == ()


def test_the_report_names_assumed_rates_and_etfs_are_priced_as_funds(tmp_path: Path) -> None:
    segments = {
        name: {**t, "brokerage": [{**x, "verification": "assumed"} for x in t["brokerage"]]}
        for name, t in COSTS.segments.items()
    }
    costs = replace(COSTS, segments=segments)
    book = Book(tmp_path, adapter=lambda f: PaperAdapter(f / "broker.json", CASH, costs))
    book.oms.submit([Intent(SAFE, "buy", 100), Intent("NIFTYBEES", "buy", 100)], market())
    report = book.oms.settle(session(), atr=ATR)
    assert {f.instrument for f in report.fills} == {"equity_fund_unit", "other_fund_unit"}
    assert "brokerage" in report.assumed


def test_the_kill_switch_cancels_sells_and_moves_to_the_safe_etf(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.oms.submit([Intent("S00", "sell", 100)], market(last, trade))
    results = book.oms.kill("manual", "owner", market(last, trade))
    assert book.kill.status().halted
    assert {r.symbol for r in results} == {*STOCKS[:16], SAFE}
    assert {r.status for r in results} == {"open"}
    assert all(r.client_id.split("-")[3] == "K" for r in results)
    assert any("KILL SWITCH" in a for a in book.alerts)


def test_a_halted_switch_blocks_buys(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.kill.trip("manual", "test", now=book.clock())
    results = book.oms.submit(buys(STOCKS[:16]), market())
    assert all("kill_switch_halted" in r.reasons for r in results)


def test_a_kill_switch_that_cannot_save_stops_the_oms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)

    def broken(*_: object, **__: object) -> None:
        raise KillSwitchError("DO NOT TRADE")

    monkeypatch.setattr(book.kill, "trip", broken)
    with pytest.raises(KillSwitchError):
        book.oms.kill("manual", "owner", market())
    assert any("DO NOT TRADE" in a for a in book.alerts)
    with pytest.raises(KillSwitchError):
        book.oms.submit(buys(STOCKS[:16]), market())


def test_a_drawdown_to_the_last_rung_trips(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled(quantity=150)  # about a quarter of the book: the turnover limit
    crash = {s: bar(s, "1", "1") for s in STOCKS}
    book.oms.settle(session(date(2026, 12, 29), bars=crash), atr=ATR)
    assert "drawdown_ladder" in book.kill.status().reason


def test_orders_are_rate_limited(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    assert sum(book.clock.slept) >= 7  # 16 orders at 2 a second


def test_only_paper_mode_is_accepted(tmp_path: Path) -> None:
    book = Book(tmp_path)
    with pytest.raises(ValueError, match="paper"):
        Oms(
            tmp_path / "live.duckdb",
            book.adapter,
            book.kill,
            book.oms.config,
            COSTS,
            mode="live",
            algo_tag="x",
            initial_cash=CASH,
            alert=print,
            previous_session=lambda day: day,
        )


def test_a_halt_from_outside_is_carried_out_the_next_evening(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    book.kill.trip("manual", "from the UI", now=book.clock())
    last, trade = book.next_day()
    (strategy,) = book.oms.submit([Intent("S16", "buy", 10)], market(last, trade))
    assert strategy.reasons == ("kill_switch_halted",)
    exits = [o for o in book.oms.orders() if o.origin == "kill_switch"]
    assert {o.symbol for o in exits} == {*STOCKS[:16], SAFE}
    assert {o.status for o in exits} == {"open"}


def test_a_halt_is_not_lost_by_a_crash_after_the_settlement_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)
    book.filled(quantity=150)
    crash = session(date(2026, 12, 29), bars={s: bar(s, "1", "1") for s in STOCKS})

    def die(*_: object) -> None:
        raise RuntimeError("power cut")

    monkeypatch.setattr(type(book.oms), "_after", die)
    with pytest.raises(RuntimeError):
        book.oms.settle(crash, atr=ATR)
    monkeypatch.undo()
    book.reopen()
    book.oms.settle(crash, atr=ATR)
    assert "drawdown_ladder" in book.kill.status().reason


def test_too_many_pending_sessions_trips_stale_data(tmp_path: Path) -> None:
    book = Book(tmp_path)
    results = book.oms.submit(buys(STOCKS[:16]), market(pending_sessions=6))
    assert {r.status for r in results} == {"refused"}
    assert "stale_data" in book.kill.status().reason


def test_an_order_on_a_split_day_keeps_its_shares_and_rescales_its_limit(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    report = book.oms.settle(session(bars={"S00": bar("S00", "50", ratio=D(2))}), atr=ATR)
    assert report.expired == {}
    assert book.oms.positions()["S00"] == 100
    order = next(o for o in book.oms.orders() if o.symbol == "S00")
    assert order.shortfall_bps == D(15)  # against the close in the new shares


def test_a_new_order_system_starts_with_the_paper_capital(tmp_path: Path) -> None:
    oms = Oms(
        tmp_path / "state.duckdb",
        PaperAdapter(tmp_path / "broker.json", CASH, COSTS),
        started_switch(tmp_path / "kill"),
        CONFIG,
        COSTS,
        mode="paper",
        algo_tag="qp-test",
        alert=lambda _message: None,
        previous_session=lambda day: day - timedelta(days=1),
    )
    assert oms.initial_cash == CONFIG.capital.paper() == D(1_000_000)


# --- the build plan in paper (rules rewrite, fix 2) ----------------------------------------------


def test_a_first_build_is_bought_in_one_session_past_the_turnover_limit(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 300 for s in STOCKS[:16]})  # 48% of the account
    results = book.oms.work_plan(market())
    assert {r.status for r in results} == {"open"}
    assert sum(r.quantity for r in results) == 16 * 300


def test_working_the_plan_twice_in_one_evening_sends_nothing_new(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 100 for s in STOCKS[:16]})
    first = book.oms.work_plan(market())
    again = book.oms.work_plan(market())
    assert [r.client_id for r in again] == [r.client_id for r in first]
    plan = book.oms.plan()
    assert plan is not None and plan.sessions_left == 5  # sessions count as they settle


def test_a_later_plan_is_a_rebalance_held_to_the_turnover_limit(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 300 for s in STOCKS[:16]})  # 48% of the account held
    book.oms.work_plan(market())
    book.oms.settle(session(), atr=ATR)
    last, trade = book.next_day()
    book.oms.set_plan({s: 0 for s in STOCKS[:16]})
    book.oms.set_plan({s: 0 for s in STOCKS[:16]})  # the second replaces the first
    plan = book.oms.plan()
    assert plan is not None and plan.kind == "rebalance"
    results = book.oms.work_plan(market(last, trade))
    sold = sum(r.quantity for r in results if r.side == "sell")
    assert 0 < sold * 100 <= 250_100  # 25% of the account, of 4,800 shares held


def test_a_halt_drops_the_plan(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 100 for s in STOCKS[:16]})
    book.oms.kill("manual", "test", market())
    assert book.oms.plan() is None


def test_an_unfilled_plan_lapses_with_an_alert(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({"S00": 100})  # one name: the 15-name rule refuses it every time
    day = LAST
    for _ in range(6):
        trade = day + timedelta(days=1)
        book.clock.now = evening(day)
        book.oms.work_plan(market(day, trade))
        book.oms.settle(session(trade), atr=ATR)
        day = trade
    assert book.oms.plan() is None
    assert any("plan lapsed" in a for a in book.alerts)


FIRST_SIXTEEN = {s: 100 for s in STOCKS[:16]}


@pytest.mark.parametrize("held", [False, True])
def test_a_plan_does_not_survive_a_halt_it_did_not_see(tmp_path: Path, held: bool) -> None:
    # `qp kill` trips the switch directly, and it can be restarted before the next run
    book = Book(tmp_path)
    if held:
        book.filled()
        book.next_day()
    book.oms.set_plan({s: 200 for s in STOCKS[:16]})
    book.kill.trip("manual", "test", now=book.clock.now)
    restart(book.kill, tmp_path, book.clock.now)
    assert book.oms.plan() is None
    assert any("plan dropped" in a for a in book.alerts)


def test_a_plan_ages_with_every_settled_session_worked_or_not(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan(FIRST_SIXTEEN)
    day = LAST
    for _ in range(5):  # the daily run settles the sessions it catches up on
        day += timedelta(days=1)
        book.clock.now = evening(day)
        book.oms.settle(session(day), atr=ATR)
    assert book.oms.plan() is None
    assert any("plan lapsed" in a for a in book.alerts)


def test_replacing_a_plan_cancels_what_rests_for_the_old_one(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 300 for s in STOCKS[:16]})
    book.oms.work_plan(market())
    book.oms.set_plan(FIRST_SIXTEEN)
    book.oms.work_plan(market())
    book.oms.settle(session(), atr=ATR)
    assert book.oms.positions() == {}  # nothing of the old plan filled
    last, trade = book.next_day()
    book.oms.work_plan(market(last, trade))
    book.oms.settle(session(trade), atr=ATR)
    assert book.oms.positions() == FIRST_SIXTEEN


def test_no_restart_waiver_when_the_kill_sold_nothing(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.oms.kill("manual", "test", market(last, trade))
    restart(book.kill, tmp_path, book.clock.now)  # before the sells filled
    book.oms.set_plan({s: 0 for s in STOCKS[:16]})
    plan = book.oms.plan()
    assert plan is not None and plan.kind == "rebalance"


def test_setting_the_restart_plan_twice_keeps_it_a_restart(tmp_path: Path) -> None:
    # the daily run may stop after `set_plan` and be run again the same evening
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.oms.kill("manual", "test", market(last, trade))
    book.oms.settle(session(trade), atr=ATR)
    restart(book.kill, tmp_path, book.clock.now)
    for _ in range(2):
        book.oms.set_plan(FIRST_SIXTEEN)
        plan = book.oms.plan()
        assert plan is not None and plan.kind == "restart"


# --- which halts sell (rules rewrite, fix 9) -----------------------------------------------------


@pytest.mark.parametrize("trigger", ["stale_data", "reconciliation_mismatch", "order_errors"])
def test_a_halt_other_than_drawdown_or_manual_freezes_the_book(
    tmp_path: Path, trigger: str
) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    results = book.oms.kill(trigger, "test", market(last, trade))
    assert results == [] and book.kill.status().halted
    book.oms.submit([], market(last, trade))
    book.oms.settle(session(trade), atr=ATR)
    assert set(book.oms.positions()) == set(STOCKS[:16])
    assert any("frozen" in a for a in book.alerts)


def test_a_drawdown_added_to_a_freeze_sells(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.oms.kill("stale_data", "test", market(last, trade))
    results = book.oms.kill("drawdown_ladder", "test", market(last, trade))
    assert {r.symbol for r in results} == {*STOCKS[:16], SAFE}


def test_a_switch_that_cannot_be_read_freezes(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.filled()
    last, trade = book.next_day()
    book.kill.path.write_text("not json", encoding="utf-8")
    book.oms.submit([], market(last, trade))
    assert not [o for o in book.oms.orders() if o.origin == "kill_switch"]


# --- carried over from the fix 2 reviews ----------------------------------------------------------


def test_setting_the_same_plan_twice_the_same_evening_keeps_its_orders(tmp_path: Path) -> None:
    book = Book(tmp_path)
    for _ in range(2):  # the daily run stopped after sending and was run again
        book.oms.set_plan(FIRST_SIXTEEN)
        book.oms.work_plan(market())
    book.oms.settle(session(), atr=ATR)
    assert book.oms.positions() == FIRST_SIXTEEN


def test_orders_resting_across_a_halt_and_restart_are_cancelled(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    book.kill.trip("manual", "ui", now=book.clock.now)
    restart(book.kill, tmp_path, book.clock.now)
    assert book.oms.settle(session(), atr=ATR).fills == ()
    assert book.oms.positions() == {}


# --- the peak, the lifetime reference and the -15% rung (rules rewrite, fixes 7, 8) ---------------


def crash(day: date, price: str) -> SessionData:
    return session(day, bars={s: bar(s, price, price) for s in STOCKS})


def big(book: Book) -> None:
    """16 names, 88% of the account. A wide ATR puts the disaster stops out of the way."""
    book.oms.set_plan({s: 550 for s in STOCKS[:16]})
    book.oms.work_plan(market())
    book.oms.settle(session(), atr={s: 10.0 for s in ALL})


def test_the_peak_resets_only_after_a_drawdown_halt(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    first = book.oms.peak()
    book.oms.kill("manual", "x", market(*book.next_day()))
    restart(book.kill, tmp_path, book.clock.now)
    assert book.oms.peak() == first
    book.kill.trip("drawdown_ladder", "x", now=book.clock.now + timedelta(minutes=2))
    restart(book.kill, tmp_path, book.clock.now + timedelta(minutes=3))
    assert book.oms.peak() < first  # the last verified equity, after the costs of the first buys


def test_35_percent_below_the_lifetime_reference_halts_for_review(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    report = book.oms.settle(crash(TRADE + timedelta(days=1), "20"), atr=ATR)
    assert report.equity is not None and report.equity < D(650000)
    status = book.kill.status()
    assert status.lifetime and "drawdown_ladder" in status.triggers


def test_the_rung_sells_to_half_the_running_share_and_lifts_below_12_percent(
    tmp_path: Path,
) -> None:
    book = Book(tmp_path)
    big(book)  # 96% in shares
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    report = book.oms.settle(crash(day, "82"), atr=ATR)  # about -16%
    assert report.equity is not None and book.oms.rung() == "selling"
    assert not book.kill.status().halted
    last, trade = day, day + timedelta(days=1)
    quotes = {s: Quote(D(82), last) for s in STOCKS} | {SAFE: Quote(D(100), last)}
    results = book.oms.work_plan(market(last, trade, quotes=quotes, running_share=D("0.6")))
    assert results and {r.side for r in results} == {"sell"}
    book.oms.settle(crash(trade, "82"), atr=ATR)
    worth = sum(q * 82 for q in book.oms.positions().values())
    assert worth <= D("0.3") * (book.oms.cash() + worth)
    quotes = {s: Quote(D(82), trade) for s in STOCKS} | {SAFE: Quote(D(100), trade)}
    book.clock.now = evening(trade)
    book.oms.work_plan(market(trade, trade + timedelta(days=1), quotes=quotes))
    assert book.oms.rung() == "active"
    book.oms.set_plan(FIRST_SIXTEEN)  # still 16% under the peak
    assert book.oms.rung() == "active"


def test_missing_prices_do_not_end_the_sell_down(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.oms.settle(crash(day, "82"), atr=ATR)
    nothing: dict[str, Quote] = {}
    book.oms.work_plan(market(day, day + timedelta(days=1), quotes=nothing))
    assert book.oms.rung() == "selling"
    assert any("no price" in a for a in book.alerts)


def test_the_peak_resets_to_the_equity_before_the_restart(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    before = book.oms.peak()
    book.kill.trip("drawdown_ladder", "x", now=book.clock.now)
    restart(book.kill, tmp_path, book.clock.now)
    book.oms.settle(crash(TRADE + timedelta(days=1), "82"), atr=ATR)  # -16% after the restart
    assert book.oms.peak() > before * D("0.99") and book.oms.rung() == "selling"


def test_a_lifetime_halt_that_cannot_be_saved_stops_the_oms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book(tmp_path)
    big(book)

    def broken(*_: object, **__: object) -> None:
        raise KillSwitchError("DO NOT TRADE")

    monkeypatch.setattr(book.kill, "trip", broken)
    with pytest.raises(KillSwitchError):
        book.oms.settle(crash(TRADE + timedelta(days=1), "20"), atr=ATR)
    assert any(a.startswith("STOP") for a in book.alerts)


def test_a_restart_is_seen_even_when_the_history_got_shorter(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    for _ in range(2):  # two restarts the OMS has seen
        book.kill.trip("drawdown_ladder", "x", now=book.clock.now)
        restart(book.kill, tmp_path, book.clock.now)
        book.oms.peak()
        book.clock.now += timedelta(hours=1)
    book.kill.path.write_text("not json", encoding="utf-8")
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.kill.trip("drawdown_ladder", "x", now=book.clock.now)
    book.oms.settle(crash(day, "82"), atr=ATR)
    restart(book.kill, tmp_path, book.clock.now)
    assert book.oms.peak() < D("900000")


def test_the_rung_does_not_lift_on_an_unverified_session(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    book.oms.journal.put("rung", "active")
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    stale = replace(crash(day, "99"), check=checked(day, ()))
    book.oms.settle(stale, atr=ATR)
    book.oms.set_plan({})
    assert book.oms.rung() == "active"


# --- forced exits and ex-dates (rules rewrite, fixes 12, 13) -------------------------------------


def rung_evening(tmp_path: Path, **changes: Any) -> tuple[Book, list[OrderRecord]]:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.oms.settle(crash(day, "82"), atr=ATR)
    quotes = {s: Quote(D(82), day) for s in ALL}
    later = replace(market(day, day + timedelta(days=1), quotes=quotes), **changes)
    return book, book.oms.work_plan(later)


def test_a_forced_sell_is_five_percent_below_the_close(tmp_path: Path) -> None:
    _, orders = rung_evening(tmp_path)
    assert orders and all(o.status == "open" for o in orders)
    assert {o.limit_price for o in orders} == {D(82) * D("0.95")}
    assert all("-F-" in o.client_id for o in orders)


def test_a_tighter_exchange_band_is_used(tmp_path: Path) -> None:
    _, orders = rung_evening(tmp_path, bands={s: D("0.03") for s in STOCKS})
    assert {o.limit_price for o in orders} == {D(82) * D("0.97")}


def test_a_rejected_forced_sell_with_an_unknown_band_is_retried_at_2_percent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = PaperAdapter.send

    def narrow(self: PaperAdapter, order: SentOrder) -> None:
        if order.side == "sell" and order.limit_price < D(82) * D("0.98"):
            raise AdapterRejected("outside the circuit band")
        real(self, order)

    monkeypatch.setattr(PaperAdapter, "send", narrow)
    book, orders = rung_evening(tmp_path)
    assert orders and all(o.status == "open" for o in orders)
    assert {o.limit_price for o in orders} == {D(82) * D("0.98")}
    assert not book.kill.status().halted  # the first try is not counted as an order error


def test_no_order_is_sent_for_a_stock_on_its_ex_date(tmp_path: Path) -> None:
    book, orders = rung_evening(tmp_path, ex_dates=frozenset({STOCKS[0]}))
    first = next(o for o in orders if o.symbol == STOCKS[0])
    assert first.status == "refused" and first.reasons == ("ex_date",)
    assert [o for o in orders if o.status == "open"]
    assert book.oms.rung() == "selling"


def test_a_kill_exit_is_forced_and_skips_the_ex_date(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.oms.settle(session(day), atr={s: 10.0 for s in ALL})
    calm = market(day, day + timedelta(days=1), ex_dates=frozenset({STOCKS[0]}))
    orders = book.oms.kill("manual", "drill", calm)
    by_symbol = {o.symbol: o for o in orders if o.side == "sell"}
    assert by_symbol[STOCKS[0]].status == "refused"
    assert by_symbol[STOCKS[1]].limit_price == D(95)


def test_work_plan_sees_a_restart_before_it_reads_the_rung(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.oms.settle(crash(day, "82"), atr=ATR)
    book.kill.trip("drawdown_ladder", "x", now=book.clock.now)
    restart(book.kill, tmp_path, book.clock.now)
    quotes = {s: Quote(D(82), day) for s in ALL}
    book.clock.now += timedelta(minutes=5)
    assert not book.oms.work_plan(market(day, day + timedelta(days=1), quotes=quotes))
    assert book.oms.rung() == ""


def test_a_practice_folder_does_not_reset_the_gate_books_drawdown(tmp_path: Path) -> None:
    drill = KillSwitch(tmp_path / "drill", practice=True)
    drill.trip("drawdown_ladder", "drill", now=evening(TRADE))
    drill.restart_practice("test", "drill", now=evening(TRADE))
    assert KillSwitch(tmp_path / "drill").restarts() == []
    assert drill.restarts()


def test_the_2_percent_retry_is_not_sent_after_a_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = PaperAdapter.send
    halted: list[bool] = []

    def narrow(self: PaperAdapter, order: SentOrder) -> None:
        if order.side == "sell" and order.limit_price < D(82) * D("0.98"):
            if not halted:
                KillSwitch(tmp_path / "kill").trip("stale_data", "x", now=evening(TRADE))
                halted.append(True)
            raise AdapterRejected("outside the circuit band")
        real(self, order)

    monkeypatch.setattr(PaperAdapter, "send", narrow)
    _, orders = rung_evening(tmp_path)
    assert orders and not [o for o in orders if o.status == "open"]


def test_an_ex_date_learned_later_cancels_the_resting_order(tmp_path: Path) -> None:
    book, orders = rung_evening(tmp_path)
    name = orders[0].symbol
    day = TRADE + timedelta(days=1)
    quotes = {s: Quote(D(82), day) for s in ALL}
    again = market(day, day + timedelta(days=1), quotes=quotes, ex_dates=frozenset({name}))
    book.oms.work_plan(again)
    stored_order = book.oms.journal.order(orders[0].client_id)
    assert stored_order is not None and stored_order.status == "cancelled"
    assert book.adapter.lookup(orders[0].client_id) is None


def test_a_band_of_zero_or_less_is_unknown(tmp_path: Path) -> None:
    _, orders = rung_evening(tmp_path, bands={s: D("-0.01") for s in STOCKS})
    assert {o.limit_price for o in orders} == {D(82) * D("0.95")}


# --- holdings with no usable price (rules rewrite, fix 11) ---------------------------------------


def stuck_day(tmp_path: Path, missing: int = 1, **changes: Any) -> tuple[Book, SessionReport, date]:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    gone = STOCKS[:missing]
    bars = {s: bar(s, "100", "100") for s in ALL if s not in gone}
    report = book.oms.settle(replace(session(day), bars=bars, **changes), atr=ATR)
    return book, report, day


def test_an_unpriced_holding_is_marked_down_35_percent(tmp_path: Path) -> None:
    book, report, _ = stuck_day(tmp_path)
    full = book.oms.cash() + sum(q * 100 for q in book.oms.positions().values())
    assert report.equity == full - 550 * 35
    assert not report.stressed


def test_a_merged_holding_keeps_its_last_price(tmp_path: Path) -> None:
    book, report, _ = stuck_day(tmp_path, merged=frozenset({STOCKS[0]}))
    assert report.equity == book.oms.cash() + sum(q * 100 for q in book.oms.positions().values())


def test_two_unpriced_names_do_not_fire_the_drawdown_ladder(tmp_path: Path) -> None:
    book, report, _ = stuck_day(tmp_path, missing=2)
    assert report.stressed
    assert report.equity == book.oms.cash() + sum(q * 100 for q in book.oms.positions().values())
    assert not book.kill.status().halted
    assert any("stop buys" in a for a in book.alerts)


def test_a_kill_exit_uses_the_last_verified_close(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    day = TRADE + timedelta(days=1)
    book.clock.now = evening(day)
    book.oms.settle(session(day), atr={s: 10.0 for s in ALL})
    quotes = {s: Quote(D(120), day) for s in ALL}
    check = checked(day, [s for s in ALL if s != STOCKS[0]])
    doubtful = market(day, day + timedelta(days=1), quotes=quotes, check=check)
    orders = book.oms.kill("manual", "drill", doubtful)
    first = next(o for o in orders if o.symbol == STOCKS[0])
    assert first.status == "open" and first.limit_price == D(95)


def next_day(day: date) -> date:
    return day + timedelta(days=1)


def gap(book: Book, price: str, missing: int = 1) -> SessionReport:
    """Settle the session after the build, with the first `missing` names not trading."""
    day = next_day(TRADE)
    book.clock.now = evening(day)
    bars = {s: bar(s, price, price) for s in ALL if s not in STOCKS[:missing]}
    return book.oms.settle(replace(session(day), bars=bars), atr=ATR)


def test_two_unpriced_names_do_not_hide_a_real_fall(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    report = gap(book, "70", missing=2)  # the others are down 30% even at last prices
    assert report.stressed and book.kill.status().halted


def test_a_stuck_name_does_not_freeze_the_peak(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    gap(book, "130")
    assert book.oms.peak() > D("1200000")


def test_a_close_never_verified_is_not_used_for_a_kill_exit(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.set_plan({s: 550 for s in STOCKS[:16]})
    book.oms.work_plan(market())
    doubtful = replace(session(), check=checked(TRADE, [s for s in ALL if s != STOCKS[0]]))
    book.oms.settle(doubtful, atr={s: 10.0 for s in ALL})
    check = checked(TRADE, [s for s in ALL if s != STOCKS[0]])
    orders = book.oms.kill("manual", "drill", market(TRADE, next_day(TRADE), check=check))
    first = next(o for o in orders if o.symbol == STOCKS[0])
    assert first.status == "refused"


# -- prices unchecked for too long (owner decision 2026-12-31) ----------------------------------


@pytest.mark.parametrize("unchecked", [5, None])
def test_long_unchecked_prices_stop_trading_without_a_halt(
    tmp_path: Path, unchecked: int | None
) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    book.oms.settle(session(), atr=ATR)
    held_before = book.oms.positions()
    book.clock.now = evening(TRADE)
    orders = [*buys(["S17"]), Intent("S00", "sell", 10)]
    results = book.oms.submit(orders, market(TRADE, NEXT, unchecked_sessions=unchecked))
    assert [r.reasons for r in results] == [("unchecked_prices",)] * 2
    assert not book.kill.status().halted
    assert book.oms.positions() == held_before
    assert any("no buys and no sells" in a for a in book.alerts)


def test_trading_resumes_once_prices_are_checked_again(tmp_path: Path) -> None:
    book = Book(tmp_path)
    book.oms.submit(buys(STOCKS[:16]), market())
    book.oms.settle(session(), atr=ATR)
    book.clock.now = evening(TRADE)
    (first,) = book.oms.submit(buys(["S17"]), market(TRADE, NEXT, unchecked_sessions=5))
    assert first.reasons == ("unchecked_prices",)
    book.alerts.clear()
    book.clock.now = evening(TRADE)
    (result,) = book.oms.submit(buys(["S17"]), market(TRADE, NEXT, unchecked_sessions=0))
    assert result.status == "open"
    assert not any("unchecked" in a for a in book.alerts)


def test_unchecked_prices_alert_before_anything_stops(tmp_path: Path) -> None:
    book = Book(tmp_path)
    results = book.oms.submit(buys(STOCKS[:16]), market(unchecked_sessions=1))
    assert {r.status for r in results} == {"open"}
    assert any("unchecked for 1 session" in a for a in book.alerts)


# -- fix 11 wiring: each of these fails if the line it covers is removed ------------------------


def settle_without(book: Book, missing: list[str], **changes: Any) -> SessionReport:
    day = next_day(TRADE)
    book.clock.now = evening(day)
    bars = {s: bar(s) for s in ALL if s not in missing}
    return book.oms.settle(replace(session(day), bars=bars, **changes), atr=ATR)


@pytest.mark.parametrize(("missing", "stressed"), [(1, False), (2, True)])
def test_the_gate_is_told_of_stuck_names_and_stress(
    tmp_path: Path, missing: int, stressed: bool
) -> None:
    book = Book(tmp_path)
    big(book)
    settle_without(book, STOCKS[:missing])
    day = next_day(TRADE)
    quotes = {s: Quote(D(100), day) for s in ALL if s not in STOCKS[:missing]}
    state = book.oms.gate_state(market(day, next_day(day), quotes=quotes))
    assert state.stressed is stressed
    assert sorted(state.stuck) == STOCKS[:missing]


def test_an_unverified_close_is_not_what_a_holding_is_worth(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    before = settle_without(book, []).equity
    third = next_day(next_day(TRADE))
    book.clock.now = evening(third)
    bad = checked(third, ALL, {STOCKS[0]: "not confirmed"})
    after = book.oms.settle(session(third, bars={STOCKS[0]: bar(STOCKS[0], "97")}, check=bad),
                            atr=ATR)  # fmt: skip
    assert after.equity == before


def test_the_mark_of_an_unverified_name_is_rescaled_for_a_split(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    before = settle_without(book, []).equity
    third = next_day(next_day(TRADE))
    book.clock.now = evening(third)
    bad = checked(third, ALL, {STOCKS[0]: "not confirmed"})
    split = {STOCKS[0]: bar(STOCKS[0], "50", ratio=D(2))}
    assert book.oms.settle(session(third, bars=split, check=bad), atr=ATR).equity == before


def test_the_sell_down_counts_a_stuck_name_in_full(tmp_path: Path) -> None:
    book = Book(tmp_path)
    big(book)
    settle_without(book, [])
    book.oms.journal.put("rung", "selling")
    day = next_day(TRADE)
    quotes = {s: Quote(D(100), day) for s in ALL if s != STOCKS[0]}
    context = market(day, next_day(day), quotes=quotes, running_share=D("0.6"))
    equity = book.oms.gate_state(context).cash + sum(100 * q for q in book.oms.positions().values())
    sold = {r.symbol: r.quantity for r in book.oms.work_plan(context)}
    left = sum(100 * (q - sold.get(s, 0)) for s, q in book.oms.positions().items() if s != SAFE)
    assert sold and STOCKS[0] not in sold
    assert left <= D("0.3") * equity


@pytest.mark.parametrize("trigger", ["manual", "drawdown_ladder"])
def test_a_kill_still_sells_the_book_while_prices_are_unchecked(
    tmp_path: Path, trigger: str
) -> None:
    book = Book(tmp_path)
    big(book)
    settle_without(book, [])
    day = next_day(TRADE)
    context = market(day, next_day(day), unchecked_sessions=9)
    orders = book.oms.kill(trigger, "x", context)
    sells = [o for o in orders if o.side == "sell"]
    assert sells and {o.status for o in sells} == {"open"}
