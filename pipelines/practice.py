"""The practice account and its evening cycle (P1-13, piece 1).

A paper account in its own folder, used to find bugs in orders, fills, reconciliation and the kill
switch (rules rewrite, "Practice paper"). It never counts towards the paper gate or live. Every path
comes from `Account`, so the kill switch, the journal and the broker are always the same folder's.

The data comes from the caller (`Inputs`): this module may not import `qp.data`, so it reads no
price itself and cannot reach the holdout. Not called by the daily run yet.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from filelock import FileLock, Timeout

from qp.execution.journal import OrderRecord
from qp.execution.oms import WORKING, Oms, SessionReport
from qp.execution.paper import PaperAdapter
from qp.execution.types import MarketContext, SessionData
from qp.risk.config import RiskConfig
from qp.risk.killswitch import KillSwitch
from qp.validation.costs import CostsConfig

ALGO_TAG = "qp-practice"
_DECIDED = "practice_decided"  # journal key: the evening whose rebalance decision is taken
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


class PracticeError(Exception):
    """The practice account may not be used as asked."""


@dataclass(frozen=True)
class Account:
    folder: Path

    @property
    def journal(self) -> Path:
        return self.folder / "journal.duckdb"

    @property
    def broker(self) -> Path:
        return self.folder / "broker.json"

    @property
    def lock(self) -> Path:
        return self.folder / "practice.lock"


class Inputs(Protocol):
    """The data of an evening. `symbols` are the holdings and the names with a resting order; a
    close check must also cover every name that may be wanted."""

    def session(self, day: date, symbols: frozenset[str]) -> SessionData: ...
    def atr(self, day: date) -> Mapping[str, float]: ...
    def context(
        self, last_session: date, trade_date: date, symbols: frozenset[str]
    ) -> MarketContext: ...


# This evening's quantities to hold, or None if it is not a rebalance. None is kept as the evening's
# decision, so missing data must raise instead.
Targets = Callable[[Oms, MarketContext], Mapping[str, int] | None]


@dataclass(frozen=True)
class Evening:
    reports: list[SessionReport]  # the sessions newly settled, the latest last
    orders: list[OrderRecord]  # all recorded for the next session: kill exits and refused too


def account(root: Path, name: str) -> Account:
    """The account `name` under `root/practice`. Nothing is created."""
    if not _NAME.fullmatch(name):
        raise PracticeError(f"not a practice account name (letters, digits, - and _): {name!r}")
    return Account(root / "practice" / name)


def _switch(acct: Account) -> KillSwitch:
    return KillSwitch(acct.folder, practice=True)


def _require_started(acct: Account) -> None:
    # the switch keeps `.seen` beside its state, so a lost state file still counts as started
    state = _switch(acct).path
    if not (state.exists() or state.with_suffix(".seen").exists()):
        raise PracticeError(f"{acct.folder} was never started: run `start` first")


@contextmanager
def _locked(acct: Account) -> Iterator[None]:
    """One writer at a time. It does not wait."""
    acct.folder.mkdir(parents=True, exist_ok=True)
    lock = FileLock(acct.lock)
    try:
        lock.acquire(timeout=0)
    except Timeout as error:
        raise PracticeError(f"{acct.folder} is in use by another run") from error
    try:
        yield
    finally:
        lock.release()


def start(acct: Account, human: str, now: datetime) -> None:
    """Run the account's kill switch for the first time (`KillSwitch.first_start`)."""
    with _locked(acct):
        _switch(acct).first_start(human, acct.journal, now=now)


def restart(acct: Account, human: str, reason: str, now: datetime) -> None:
    """A practice restart: a person and a one-line reason."""
    # checked first: a restart of an unused switch records a halt, which uses up its first start
    _require_started(acct)
    with _locked(acct):
        _switch(acct).restart_practice(human, reason, now=now)


@contextmanager
def open_oms(
    acct: Account,
    config: RiskConfig,
    costs: CostsConfig,
    alert: Callable[[str], None],
    *,
    previous_session: Callable[[date], date],
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Iterator[Oms]:
    """The account's order system, holding its lock until the block ends."""
    _require_started(acct)
    with _locked(acct):
        cash = config.capital.paper()
        clocks = {} if clock is None else {"clock": clock}
        sleeps = {} if sleep is None else {"sleep": sleep}
        oms = Oms(
            acct.journal,
            PaperAdapter(acct.broker, cash, costs),
            _switch(acct),
            config,
            costs,
            mode="paper",
            algo_tag=ALGO_TAG,
            initial_cash=cash,
            alert=alert,
            previous_session=previous_session,
            **clocks,  # type: ignore[arg-type]
            **sleeps,  # type: ignore[arg-type]
        )
        try:
            yield oms
        finally:
            oms.journal.close()


def _symbols(oms: Oms) -> frozenset[str]:
    resting = {o.symbol for o in oms.orders() if o.status in WORKING}
    return frozenset(oms.positions()) | resting


def _decide(oms: Oms, last: date, market: MarketContext, targets: Targets) -> None:
    """Take the evening's decision once. A new plan cancels resting orders, a sell-down's too, and
    a cancelled order is never sent again, so a rerun keeps the first decision. A halt since then
    changes the key; an evening decided while halted is not kept."""
    status = oms.switch.status()
    key = f"{last.isoformat()} {status.halt_id}"
    if oms.journal.get(_DECIDED) == key:
        return
    if (wanted := targets(oms, market)) is not None:
        oms.set_plan(wanted)
    # after the plan: a crash in between has sent nothing, so deciding again is safe
    if not status.halted:
        oms.journal.put(_DECIDED, key)


def advance(
    oms: Oms,
    sessions: Sequence[date],
    inputs: Inputs,
    next_session: Callable[[date], date],
    targets: Targets,
) -> Evening:
    """Catch up on `sessions` (completed, oldest first), then send the latest evening's orders.

    Each unsettled session is settled in order. The latest settled one is settled again, which
    changes nothing but finishes a run that died after booking it, so the list must include it.
    Only the last session of the list gets orders, so a missed evening's orders are never sent late.
    Running it twice on one evening sends nothing new and `targets` is not asked again.
    """
    if not sessions:
        raise ValueError("no completed session to advance to")
    last = sessions[-1]
    settled = max(oms.journal.sessions(), default=date.min)
    if settled != date.min and (settled not in sessions or last < settled):
        raise ValueError(f"the sessions must end at or after {settled} and include that session")
    reports = []
    for day in sessions:
        if day >= settled:
            report = oms.settle(inputs.session(day, _symbols(oms)), inputs.atr(day))
            if day > settled:
                reports.append(report)
    market = inputs.context(last, next_session(last), _symbols(oms))
    _decide(oms, last, market, targets)
    oms.work_plan(market)
    return Evening(reports, [o for o in oms.orders() if o.trade_date == market.trade_date])
