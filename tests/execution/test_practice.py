"""The practice account and its evening cycle (P1-13, piece 1)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest
from exec_helpers import (
    ALL,
    CONFIG,
    COSTS,
    SAFE,
    STOCKS,
    Clock,
    D,
    bar,
    evening,
    market,
    session,
)

from pipelines import practice
from qp.execution.oms import Oms
from qp.execution.types import MarketContext, SessionData
from qp.risk.gate import Quote
from qp.risk.killswitch import KillSwitch, RestartRefused

DAYS = [
    date(2026, 12, 24),
    date(2026, 12, 28),
    date(2026, 12, 29),
    date(2026, 12, 30),
    date(2026, 12, 31),
    date(2027, 1, 4),
    date(2027, 1, 5),
    date(2027, 1, 6),
    date(2027, 1, 7),
    date(2027, 1, 8),
]
STARTED = datetime.fromisoformat("2026-12-01T10:00:00+00:00")
NAMES = STOCKS[:16]
PLAN = {s: 590 for s in NAMES}  # about 94% of Rs 10 lakh at Rs 100


def previous_session(day: date) -> date:
    return DAYS[DAYS.index(day) - 1]


def next_session(day: date) -> date:
    return DAYS[DAYS.index(day) + 1]


class Inputs:
    """Synthetic data: every stock at `price[day]` (default 100), the ETFs at 100."""

    def __init__(self) -> None:
        self.price: dict[date, str] = {}
        self.unchecked: int | None = 0

    def _price(self, day: date) -> str:
        return self.price.get(day, "100")

    def session(self, day: date, symbols: frozenset[str]) -> SessionData:
        price = self._price(day)
        return session(day, bars={s: bar(s, price) for s in STOCKS})

    def atr(self, day: date) -> Mapping[str, float]:
        return {s: 10.0 for s in ALL}  # stops 25% below entry

    def context(self, last: date, trade: date, symbols: frozenset[str]) -> MarketContext:
        price = D(self._price(last))
        base = market(last, trade)
        quotes = {s: Quote(price if s in STOCKS else D(100), last) for s in ALL}
        return replace(base, quotes=quotes, atr=self.atr(last), unchecked_sessions=self.unchecked)


class Run:
    def __init__(self, root: Path) -> None:
        self.acct = practice.account(root, "dummy")
        practice.start(self.acct, "aryan", STARTED)
        self.inputs = Inputs()
        self.clock = Clock(evening(DAYS[0]))
        self.alerts: list[str] = []
        self.targets: dict[str, int] | None = dict(PLAN)

    @contextmanager
    def open(self) -> Iterator[Oms]:
        with practice.open_oms(
            self.acct,
            CONFIG,
            COSTS,
            self.alerts.append,
            previous_session=previous_session,
            clock=self.clock,
            sleep=self.clock.sleep,
        ) as oms:
            yield oms

    def evening(self, upto: int) -> practice.Evening:
        """The daily run on the evening of DAYS[upto]."""
        self.clock.now = evening(DAYS[upto])
        with self.open() as oms:
            return practice.advance(
                oms,
                DAYS[: upto + 1],
                self.inputs,
                next_session,
                lambda _oms, _market: self.targets,
            )


@pytest.mark.parametrize("name", ["", " ", ".", "..", "a/b", "a\\b", "C:x", "../x", "x.."])
def test_a_bad_name_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(practice.PracticeError):
        practice.account(tmp_path, name)
    assert list(tmp_path.iterdir()) == []


def test_the_paths_come_from_the_account(tmp_path: Path) -> None:
    acct = practice.account(tmp_path, "dummy")
    assert acct.folder == tmp_path / "practice" / "dummy"
    assert {acct.journal.parent, acct.broker.parent, acct.lock.parent} == {acct.folder}
    assert (acct.journal.name, acct.broker.name) == ("journal.duckdb", "broker.json")


def test_a_new_folder_is_halted_and_start_runs_it_as_practice(tmp_path: Path) -> None:
    acct = practice.account(tmp_path, "dummy")
    assert KillSwitch(acct.folder, practice=True).status().halted
    practice.start(acct, "aryan", STARTED)
    assert not KillSwitch(acct.folder, practice=True).status().halted
    assert KillSwitch(acct.folder).status().halted  # never for the gate or live
    assert [p.name for p in tmp_path.iterdir()] == ["practice"]
    assert [p.name for p in (tmp_path / "practice").iterdir()] == ["dummy"]


def test_a_second_start_and_a_blank_human_are_refused(tmp_path: Path) -> None:
    acct = practice.account(tmp_path, "dummy")
    with pytest.raises(RestartRefused):
        practice.start(acct, "  ", STARTED)
    practice.start(acct, "aryan", STARTED)
    with pytest.raises(RestartRefused):
        practice.start(acct, "aryan", STARTED)


def test_nothing_opens_or_restarts_before_the_start(tmp_path: Path) -> None:
    acct = practice.account(tmp_path, "dummy")
    with (
        pytest.raises(practice.PracticeError, match="never started"),
        practice.open_oms(acct, CONFIG, COSTS, print, previous_session=previous_session),
    ):
        pass
    with pytest.raises(practice.PracticeError, match="never started"):
        practice.restart(acct, "aryan", "why", STARTED)
    assert not acct.journal.exists()
    practice.start(acct, "aryan", STARTED)  # the refusals did not use up the first start


def test_the_first_evening_settles_and_buys_and_a_rerun_sends_nothing_new(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    first = run.evening(0)
    assert [r.session for r in first.reports] == [DAYS[0]]
    assert {(o.symbol, o.side, o.status, o.trade_date) for o in first.orders} == {
        (s, "buy", "open", DAYS[1]) for s in NAMES
    }
    broker = run.acct.broker.read_text(encoding="utf-8")
    again = run.evening(0)
    assert again.orders == first.orders
    assert run.acct.broker.read_text(encoding="utf-8") == broker
    with run.open() as oms:
        assert len(oms.orders()) == len(NAMES)


def test_the_next_session_fills_reconciles_and_sets_the_stops(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.evening(0)
    run.targets = None  # no rebalance this evening
    second = run.evening(1)
    report = second.reports[-1]
    assert report.session == DAYS[1]
    assert {f.symbol for f in report.fills} == set(NAMES)
    assert report.mismatches == ()
    assert second.orders == []
    with run.open() as oms:
        assert oms.positions() == PLAN
        assert oms.reconcile() == ()
        assert set(oms.journal.stops()) == set(NAMES)


def test_two_missed_sessions_both_settle_and_only_the_latest_gets_orders(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    run.targets = {s: 100 for s in NAMES}
    run.evening(0)
    run.targets = {s: 200 for s in NAMES}
    late = run.evening(2)  # DAYS[1]'s evening never ran
    assert [r.session for r in late.reports] == [DAYS[1], DAYS[2]]
    assert {o.trade_date for o in late.orders} == {DAYS[3]}
    with run.open() as oms:
        assert set(oms.journal.sessions()) == set(DAYS[:3])
        assert {o.trade_date for o in oms.orders()} == {DAYS[1], DAYS[3]}


def test_unknown_unchecked_sessions_send_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.inputs.unchecked = None
    result = run.evening(0)
    assert {o.status for o in result.orders} == {"refused"}
    assert all("unchecked_prices" in o.reasons for o in result.orders)
    broker = json.loads(run.acct.broker.read_text(encoding="utf-8"))
    assert broker["seen"] == []  # the paper broker was never sent an order


def test_injected_falls_reach_the_sell_down_then_the_kill_and_restart_rebuilds(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    run.evening(0)
    run.targets = None
    run.evening(1)  # bought at 100
    run.inputs.price.update({DAYS[2]: "130", DAYS[3]: "105", DAYS[4]: "105"})
    run.evening(2)  # a new peak
    sell_down = run.evening(3)  # 18% under it
    assert {(o.side, o.origin) for o in sell_down.orders} == {("sell", "forced")}
    with run.open() as oms:
        assert oms.rung() == "selling"
    run.evening(4)
    with run.open() as oms:
        assert oms.rung() == "active"

    run.inputs.price.update({d: "85" for d in DAYS[5:]})
    killed = run.evening(5)
    status = KillSwitch(run.acct.folder, practice=True).status()
    assert status.halted
    assert status.triggers == {"drawdown_ladder"}
    assert any(a.startswith("KILL SWITCH") for a in run.alerts)
    assert {(o.origin, o.status) for o in killed.orders} == {("kill_switch", "open")}
    assert {(o.symbol, o.side) for o in killed.orders} == {
        *((s, "sell") for s in NAMES),
        (SAFE, "buy"),
    }
    run.evening(6)
    with run.open() as oms:
        assert set(oms.positions()) == {SAFE}

    for reason in ("", "two\nlines"):
        with pytest.raises(RestartRefused):
            practice.restart(run.acct, "aryan", reason, run.clock())
    practice.restart(run.acct, "aryan", "drill: injected falls", run.clock())
    run.targets = {**{s: 100 for s in NAMES}, SAFE: 0}
    funding = run.evening(7)  # the money is in the safe ETF: it is sold first
    assert (SAFE, "sell", "open") in {(o.symbol, o.side, o.status) for o in funding.orders}
    with run.open() as oms:
        plan = oms.plan()
        assert plan is not None
        assert plan.kind == "restart"
    run.targets = None
    rebuild = run.evening(8)
    assert {(o.symbol, o.side, o.status) for o in rebuild.orders} == {
        (s, "buy", "open") for s in NAMES
    }


def test_the_lock_refuses_a_second_writer(tmp_path: Path) -> None:
    run = Run(tmp_path)
    with run.open():
        with pytest.raises(practice.PracticeError, match="in use"), run.open():
            pass
        with pytest.raises(practice.PracticeError, match="in use"):
            practice.restart(run.acct, "aryan", "why", run.clock())
        with pytest.raises(practice.PracticeError, match="in use"):
            practice.start(run.acct, "aryan", STARTED)
    with run.open() as oms:  # released
        assert oms.positions() == {}


def test_sessions_behind_the_journal_are_refused(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.evening(1)
    with run.open() as oms:
        # behind the journal, and without the latest settled day (DAYS[1])
        for sessions in ([], DAYS[:1], [DAYS[0], DAYS[2]], [DAYS[2]]):
            with pytest.raises(ValueError, match="session"):
                practice.advance(oms, sessions, run.inputs, next_session, lambda *_: None)


class DiedError(Exception):
    pass


def die(*_: object, **__: object) -> None:
    raise DiedError


def test_a_rerun_with_other_targets_changes_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path)
    first = run.evening(0)
    broker = run.acct.broker.read_text(encoding="utf-8")
    run.targets = {s: 100 for s in NAMES}
    assert run.evening(0).orders == first.orders
    assert run.acct.broker.read_text(encoding="utf-8") == broker


def test_a_rerun_with_targets_keeps_the_sell_down_orders(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.evening(0)
    run.targets = None
    run.evening(1)
    run.inputs.price.update({DAYS[2]: "130", DAYS[3]: "105"})
    run.evening(2)
    first = run.evening(3)
    assert {(o.origin, o.status) for o in first.orders} == {("forced", "open")}
    run.targets = dict(PLAN)
    assert run.evening(3).orders == first.orders


def test_a_run_that_died_after_booking_is_finished_by_the_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run(tmp_path)
    run.evening(0)
    run.targets = None
    run.evening(1)
    run.inputs.price.update({DAYS[2]: "130", DAYS[3]: "105"})
    run.evening(2)
    with monkeypatch.context() as patch:
        patch.setattr(Oms, "_after", die)  # the session is booked, the ladder has not run
        with pytest.raises(DiedError):
            run.evening(3)
    with run.open() as oms:
        assert DAYS[3] in oms.journal.sessions()
        assert oms.rung() == ""
    again = run.evening(3)
    assert {(o.side, o.origin, o.status) for o in again.orders} == {("sell", "forced", "open")}


def test_a_run_that_died_after_the_plan_still_sends_the_first_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(Oms, "work_plan", die)
        with pytest.raises(DiedError):
            run.evening(0)
    run.targets = {s: 100 for s in NAMES}
    again = run.evening(0)
    assert {(o.symbol, o.quantity, o.status) for o in again.orders} == {
        (s, 590, "open") for s in NAMES
    }


def test_a_halted_evening_decides_nothing_so_a_restart_the_same_evening_can(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    KillSwitch(run.acct.folder, practice=True).trip("manual", "drill", now=run.clock())
    assert run.evening(0).orders == []
    practice.restart(run.acct, "aryan", "drill over", run.clock())
    assert {o.status for o in run.evening(0).orders} == {"open"}
