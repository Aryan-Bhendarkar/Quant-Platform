"""A small paper book for the execution tests: 20 shares and two ETFs at Rs 100."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from qp.execution.oms import Oms
from qp.execution.paper import PaperAdapter
from qp.execution.types import CloseCheck, DayBar, Intent, MarketContext, SessionData
from qp.risk.config import parse
from qp.risk.gate import BLOCKING_FLAGS, Covariance, FlagCheck, Instrument, Quote
from qp.risk.killswitch import KillSwitch, RestartRefused
from qp.validation.costs import CostsConfig

ROOT = Path(__file__).resolve().parents[2]
CONFIG = parse((ROOT / "config" / "risk_limits.yaml").read_text(encoding="utf-8"))
COSTS = CostsConfig.load()
D = Decimal

STOCKS = [f"S{i:02d}" for i in range(20)]
SAFE, INDEX = "LIQUIDBEES", "NIFTYBEES"
ALL = [*STOCKS, SAFE, INDEX]
LAST = date(2026, 12, 24)
TRADE = date(2026, 12, 28)
CASH = D("1000000")


def isin(symbol: str) -> str:
    return f"IN-{symbol}"


def evening(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)  # 19:30 IST


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.slept: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


def started_switch(folder: Path) -> KillSwitch:
    """A switch cleared once by the only route there is."""
    switch = KillSwitch(folder)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    with contextlib.suppress(RestartRefused):  # the first try only records the halt
        switch.restart("test", folder / "none", folder / "none", now=now)
    halt = switch.status().halt_id
    report, result = folder / "post_mortem.md", folder / "paper_pass.json"
    report.write_text(f"first run {halt}", encoding="utf-8")
    result.write_text(
        json.dumps(
            {
                "result": "pass",
                "halt_id": halt,
                "completed_at": (now + timedelta(days=1)).isoformat(),
                "triggers": [],
                "reconciled": True,
            }
        ),
        encoding="utf-8",
    )
    switch.restart("test", report, result, now=now + timedelta(days=2))
    assert not switch.status().halted
    return switch


def restart(switch: KillSwitch, folder: Path, now: datetime) -> None:
    """A valid restart of a halted switch, a minute after `now`."""
    halt = switch.status().halt_id
    report, result = folder / "post_mortem.md", folder / "paper_pass.json"
    triggers = ["manual", "drawdown_ladder", "stale_data", "order_errors"]
    report.write_text(f"{halt} {' '.join(triggers)}", encoding="utf-8")
    done = {"result": "pass", "halt_id": halt, "triggers": triggers, "reconciled": True}
    done["completed_at"] = (now + timedelta(seconds=30)).isoformat()
    result.write_text(json.dumps(done), encoding="utf-8")
    review = folder / "review.md"  # needed for a second kill within a year
    review.write_text(f"{halt}\nSigned: test\n", encoding="utf-8")
    switch.restart("test", report, result, now=now + timedelta(minutes=1), review=review)


def checked(session: date, symbols: list[str], bad: Mapping[str, str] | None = None) -> CloseCheck:
    return CloseCheck(session, frozenset(symbols), dict(bad or {}))


def market(last: date = LAST, trade: date = TRADE, **changes: Any) -> MarketContext:
    names = tuple(ALL)
    matrix = tuple(
        tuple(0.0 if SAFE in (a, b) else (0.04 if a == b else 0.012) for b in names) for a in names
    )
    instruments = {s: Instrument("share", f"sector{i % 5}") for i, s in enumerate(STOCKS)}
    instruments[SAFE] = Instrument("etf", None)
    instruments[INDEX] = Instrument("etf", None, D("0.40"))
    base = MarketContext(
        trade_date=trade,
        last_session=last,
        pending_sessions=0,
        unchecked_sessions=0,
        quotes={s: Quote(D(100), last) for s in ALL},
        instruments=instruments,
        flags=FlagCheck(trade, BLOCKING_FLAGS, frozenset(ALL), frozenset()),
        atr={s: 2.0 for s in ALL},
        covariance=Covariance(last, names, matrix),
        check=checked(last, ALL),
        running_share=D("0.6"),
        bands={},
        ex_dates=frozenset(),
    )
    return replace(base, **changes)


def bar(symbol: str, open_: str = "100", low: str | None = None, **changes: Any) -> DayBar:
    o = D(open_)
    lo = D(low) if low else o
    base = DayBar(isin=isin(symbol), open=o, high=o, low=lo, close=o)
    return replace(base, **changes)


def session(
    day: date = TRADE, bars: Mapping[str, DayBar] | None = None, check: CloseCheck | None = None
) -> SessionData:
    every = {s: bar(s) for s in ALL}
    every.update(bars or {})
    return SessionData(day, every, check or checked(day, ALL), frozenset())


def buys(symbols: list[str], quantity: int = 100) -> list[Intent]:
    return [Intent(s, "buy", quantity) for s in symbols]


class Book:
    """An OMS over a paper adapter in `folder`; `reopen` is a process restart."""

    def __init__(
        self,
        folder: Path,
        *,
        cash: Decimal = CASH,
        adapter: Callable[[Path], Any] | None = None,
        kill: KillSwitch | None = None,
    ) -> None:
        self.folder, self.cash = folder, cash
        self.alerts: list[str] = []
        self.clock = Clock(evening(LAST))
        self.kill = kill or started_switch(folder / "kill")
        self.make = adapter or (lambda f: PaperAdapter(f / "broker.json", cash, COSTS))
        self.reopen()

    def reopen(self) -> None:
        self.adapter = self.make(self.folder)
        self.oms = Oms(
            self.folder / "state.duckdb",
            self.adapter,
            self.kill,
            CONFIG,
            COSTS,
            mode="paper",
            algo_tag="qp-test",
            initial_cash=self.cash,
            alert=self.alerts.append,
            previous_session=lambda day: day - timedelta(days=1),
            clock=self.clock,
            sleep=self.clock.sleep,
        )

    def filled(self, symbols: list[str] | None = None, quantity: int = 100) -> None:
        """Buy `symbols` (16 names) and settle the trade date."""
        self.oms.submit(buys(symbols or STOCKS[:16], quantity), market())
        self.oms.settle(session(), atr={s: 2.0 for s in ALL})

    def next_day(self) -> tuple[date, date]:
        """(last session, trade date) of the evening after the first settlement."""
        last, trade = TRADE, date(2026, 12, 29)
        self.clock.now = evening(last)
        return last, trade
