"""The one path an order takes (P1-09). Paper only.

A halt, however it was raised, cancels every resting strategy order before anything else is sent or
filled; the exits (kill orders) go on being sent, with their own bounded number of errors per run.

The equity peak resets to the last verified equity only at the restart of a drawdown halt. 35%
below the lifetime reference halts for a signed review. At -15% the book is sold down to half the
running share and held there until a rebalance finds the drawdown under 12%.

A rebalance is a build plan (`qp.decision.plan`): `set_plan` once, then `work_plan` every evening
until the plan is filled or lapses. A halt drops it; a stop fill takes its name out.

Evening: `submit` (recover, verify closes, gate, record, send). After the session: `settle`
(fills, DP charge, reconciliation, equity and drawdown, disaster stops). `kill` carries out the
kill switch. Every order passes `qp.risk.gate.check`; kills go through `KillSwitch.trip`. A
`KillSwitchError` means the halt may not be saved: the OMS alerts and sends nothing more.

The OMS assumes one writer (the daily run).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from qp.decision.limits import band_limit
from qp.decision.plan import (
    FIRST_BUILD,
    PLAN_SESSIONS,
    REBALANCE,
    RESTART,
    BuildPlan,
    limit_sells,
    rung_sells,
    waives_turnover,
)
from qp.execution.fills import cost_rates, limit_price
from qp.execution.journal import Journal, OrderRecord
from qp.execution.ledger import Ledger, day_settlement, replay
from qp.execution.serial import fill_from, fill_to
from qp.execution.types import (
    AdapterRejected,
    AdapterUnknown,
    Execution,
    Fill,
    GttStop,
    Intent,
    MarketContext,
    SentOrder,
    SessionData,
)
from qp.risk import gate
from qp.risk.config import RiskConfig
from qp.risk.killswitch import (
    LIFETIME_DRAWDOWN,
    KillSwitch,
    KillSwitchError,
    fire_plan,
)
from qp.risk.marks import (
    MERGED,
    UNCHECKED_LIMIT,
    UNKNOWN,
    UNVERIFIED,
    Stuck,
    equity_price,
    stressed,
)
from qp.validation.costs import CostsConfig, Side

# Statuses under which nothing is at the broker, so the same order may be tried again.
RETRYABLE = frozenset({"refused", "error", "not_sent"})
WORKING = frozenset({"pending", "open"})
_WAIT = 0.5  # seconds between tries to stay inside the order rate
_BPS = Decimal(10_000)


class Adapter(Protocol):
    dedupes_client_ids: bool

    def send(self, order: SentOrder) -> None: ...
    def lookup(self, client_id: str) -> SentOrder | None: ...
    def cancel(self, client_id: str) -> None: ...
    def execute(self, data: SessionData) -> Execution: ...
    def positions(self) -> dict[str, int]: ...
    def cash(self) -> Decimal: ...
    def sync_stops(self, stops: Mapping[str, GttStop]) -> None: ...


@dataclass(frozen=True)
class SessionReport:
    session: date
    fills: tuple[Fill, ...]
    expired: Mapping[str, str]
    dp_charge: Decimal
    equity: Decimal | None  # None if a holding has no close
    unverified: tuple[str, ...]  # figures above that rest on an unverified close
    assumed: tuple[str, ...]  # cost lines priced from an assumed rate (ADR 0019)
    mismatches: tuple[str, ...]
    notes: tuple[str, ...]
    stressed: bool  # too much of the book unpriced to trust the marks


def _band(market: MarketContext, symbol: str) -> Decimal | None:
    """The stock's exchange band, if it is known and makes sense."""
    band = market.bands.get(symbol)
    return band if band is not None and band > 0 else None


def client_order_id(trade_date: date, symbol: str, side: str, origin: str) -> str:
    """One order per day, symbol, side and origin, whatever its size: a retry finds it."""
    kind = {gate.KILL_ORIGIN: "K", gate.FORCED_ORIGIN: "F"}.get(origin, "S")
    return f"qp-{trade_date:%Y%m%d}-{side[:1].upper()}-{kind}-{symbol}"


def _now() -> datetime:
    return datetime.now(UTC)


class Oms:
    def __init__(
        self,
        journal: Path,
        adapter: Adapter,
        switch: KillSwitch,
        config: RiskConfig,
        costs: CostsConfig,
        *,
        mode: str,
        algo_tag: str,
        initial_cash: Decimal | None = None,
        alert: Callable[[str], None],
        previous_session: Callable[[date], date],
        clock: Callable[[], datetime] = _now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """`config` is `qp.risk.config.load().config`; `previous_session` is the NSE calendar's
        (`NseCalendar.load().previous_session`)."""
        if mode != "paper":
            raise ValueError(f"only paper mode is built, not {mode!r}")
        if not algo_tag.strip():
            raise ValueError("every order needs an algo tag")
        self.adapter, self.switch, self.config, self.costs = adapter, switch, config, costs
        self.mode, self.tag, self.alert = mode, algo_tag, alert
        self.clock, self.sleep = clock, sleep
        self.previous_session = previous_session
        # both last for one run: the next `Oms` tries the exits again
        self._no_send = False
        self._kill_errors = 0
        self.journal = Journal(journal)
        stored = self.journal.get("initial_cash")
        if stored is None:
            stored = str(config.capital.paper() if initial_cash is None else initial_cash)
            self.journal.put("initial_cash", stored)
        self.initial_cash = Decimal(stored)
        self._sent: list[datetime] = []
        self._stopped = ""

    # -- the book ---------------------------------------------------------------------------

    def ledger(self) -> Ledger:
        return replay(self.initial_cash, self.journal.events())

    def positions(self) -> dict[str, int]:
        return self.ledger().positions()

    def cash(self) -> Decimal:
        return self.ledger().cash

    def orders(self) -> list[OrderRecord]:
        return self.journal.orders()

    def reconcile(self) -> tuple[str, ...]:
        """What the ledger and the broker disagree on."""
        book = self.ledger()
        ours, theirs = book.positions(), self.adapter.positions()
        out = [
            f"{s}: ledger {ours.get(s, 0)}, broker {theirs.get(s, 0)}"
            for s in sorted({*ours, *theirs})
            if ours.get(s, 0) != theirs.get(s, 0)
        ]
        if (cash := self.adapter.cash()) != book.cash:
            out.append(f"cash: ledger {book.cash}, broker {cash}")
        return (*out, *book.problems)

    def _verified(self) -> list[tuple[date, Decimal]]:
        return sorted(
            (day, Decimal(r["equity"]))
            for day, r in self.journal.sessions().items()
            if r["equity"] is not None and not r.get("doubtful", bool(r["unverified"]))
        )

    def _sync_restarts(self) -> None:
        """Reset the references a restart resets: the peak after a drawdown halt, and the lifetime
        reference after a lifetime halt, both to the last verified equity."""
        restarts = self.switch.restarts()
        # by time, not by count: a lost state file makes the history shorter
        seen = set(json.loads(self.journal.get("restarts_seen") or "[]"))
        new = [r for r in restarts if r.at.isoformat() not in seen]
        if not new:
            return
        verified = self._verified()
        day, equity = verified[-1] if verified else (date.min, self.initial_cash)
        mark = json.dumps([day.isoformat(), str(equity)])
        with self.journal.transaction():
            if any("drawdown_ladder" in r.triggers for r in new):
                self.journal.put("peak_from", mark)
                self.journal.put("rung", "")  # a peak reset clears the -15% rung
            if any(r.lifetime for r in new):
                self.journal.put("lifetime_from", mark)
            times = sorted(seen | {r.at.isoformat() for r in new})
            self.journal.put("restarts_seen", json.dumps(times))

    def _highest_since(self, key: str) -> Decimal:
        day, base = date.min, self.initial_cash
        if raw := self.journal.get(key):
            stored_day, stored = json.loads(raw)
            day, base = date.fromisoformat(stored_day), Decimal(stored)
        return max([base, *(equity for d, equity in self._verified() if d > day)])

    def peak(self) -> Decimal:
        """The highest verified equity since the last restart from a drawdown halt."""
        self._sync_restarts()
        return self._highest_since("peak_from")

    def lifetime_reference(self) -> Decimal:
        """The highest verified equity since the last signed review of a lifetime halt."""
        self._sync_restarts()
        return self._highest_since("lifetime_from")

    def rung(self) -> str:
        """The -15% rung: "" off, "selling" while selling down, "active" once down."""
        return self.journal.get("rung") or ""

    # -- holdings with no usable price ------------------------------------------------------

    def _marks(self) -> dict[str, tuple[Decimal, int, str, bool]]:
        """symbol -> (last price, sessions without a bar, cause, whether that price was ever
        verified) at the last session."""
        sessions = self.journal.sessions()
        if not sessions:
            return {}
        stored = sessions[max(sessions)].get("marks", {})
        return {s: (Decimal(p), n, c, ok) for s, (p, n, c, ok) in stored.items()}

    def _stuck(self, usable: Mapping[str, object]) -> dict[str, Stuck]:
        """The holdings with no usable quote this evening."""
        last = self._marks()
        return {
            s: Stuck(q, last[s][0], last[s][2] or UNVERIFIED, last[s][1])
            for s, q in self.positions().items()
            if s not in usable and s in last
        }

    def _usable(self, market: MarketContext) -> dict[str, gate.Quote]:
        return {s: q for s, q in market.quotes.items() if self._unverified(market, s) is None}

    def _gate_marks(self, stuck: Mapping[str, Stuck]) -> tuple[bool, dict[str, Decimal]]:
        """Whether the book is stressed, and each stuck name's price for equity."""
        full = self.cash() + sum((s.last * s.quantity for s in stuck.values()), Decimal(0))
        prices = self._marks()
        full += sum(
            (
                prices[s][0] * q
                for s, q in self.positions().items()
                if s not in stuck and s in prices
            ),
            Decimal(0),
        )
        bad = stressed(stuck, equity=full)
        return bad, {s: equity_price(v, bad=bad) for s, v in stuck.items()}

    def _last_closes(self, intents: Sequence[Intent], market: MarketContext) -> MarketContext:
        """A kill exit may go at the last verified close when today's is not verified."""
        if market.check.session != market.last_session:
            return market
        last = self._marks()
        names = {
            i.symbol
            for i in intents
            if i.origin == gate.KILL_ORIGIN
            and i.side == "sell"
            and i.symbol in last
            and last[i.symbol][3]  # a close that was never verified is no fallback
            and i.symbol in market.quotes
            and market.check.reason(i.symbol)
        }
        if not names:
            return market
        quotes = {s: gate.Quote(last[s][0], market.last_session) for s in names}
        self.alert(f"kill exit at the last verified close: {', '.join(sorted(names))}")
        check = replace(
            market.check,
            asked=market.check.asked | names,
            unverified={s: r for s, r in market.check.unverified.items() if s not in names},
        )
        return replace(market, quotes={**market.quotes, **quotes}, check=check)

    # -- the build plan ---------------------------------------------------------------------

    def _stored_plan(self) -> tuple[BuildPlan | None, str | None]:
        raw = self.journal.get("plan")
        if not raw:
            return None, None
        stored = json.loads(raw)
        halt_id = stored.pop("halt_id")
        return BuildPlan(**stored), halt_id

    def plan(self) -> BuildPlan | None:
        """The open plan. One written before a halt is dropped here, even if this OMS never saw
        that halt: the switch may be tripped and restarted between two runs."""
        plan, halt_id = self._stored_plan()
        if plan is None:
            return None
        status = self.switch.status()
        if status.halted or status.halt_id != halt_id:
            self._save_plan(None)
            self.alert("build plan dropped: the kill switch halted since it was written")
            return None
        return plan

    def _save_plan(self, plan: BuildPlan | None) -> None:
        raw = ""
        if plan is not None:
            raw = json.dumps(
                {
                    "targets": dict(plan.targets),
                    "kind": plan.kind,
                    "sessions_left": plan.sessions_left,
                    "halt_id": self.switch.status().halt_id,
                }
            )
        self.journal.put("plan", raw)

    def set_plan(self, targets: Mapping[str, int]) -> None:
        """The quantities to hold after this rebalance. It replaces any open plan, whose resting
        orders are cancelled. Ignored while halted. A restart is the first plan after a kill that
        sold every risky holding."""
        if self.switch.status().halted:
            self.alert("no build plan while the kill switch is halted")
            return
        self._since_halt()
        self._sync_restarts()
        current = self.plan()
        if current and current.targets == dict(targets) and current.sessions_left == PLAN_SESSIONS:
            return  # the same evening's run again: its orders stand
        self._cancel_resting("replaced")
        self._lift_rung()
        risky = set(self.positions()) - {self.config.kill_switch.safe_etf}
        if self.journal.get("killed") and not risky:
            kind = RESTART
        elif any(kind == "fill" for kind, _ in self.journal.events()):
            kind = REBALANCE
        else:
            kind = FIRST_BUILD
        self._save_plan(BuildPlan(dict(targets), kind))

    def _lift_rung(self) -> None:
        verified = self._verified()
        sessions = self.journal.sessions()
        if not self.rung() or not verified or verified[-1][0] != max(sessions):
            return
        peak, equity = self.peak(), verified[-1][1]
        if 1 - equity / max(peak, equity) < gate.RUNG_LIFT:
            self.journal.put("rung", "")
            self.alert("drawdown: under 12%, the half-exposure limit is lifted")

    def _since_halt(self) -> None:
        """Cancel orders left resting from before a halt this OMS never saw."""
        status = self.switch.status()
        if status.halt_id is None:
            return
        seen = self.journal.get("halt_seen")
        if seen and seen != status.halt_id:
            self._cancel_resting("kill_switch")
        self.journal.put("halt_seen", status.halt_id)

    def _rung_orders(self, market: MarketContext) -> list[tuple[str, int]]:
        """This evening's sell-down, or nothing once the book is within half the running share."""
        held = self.positions()
        usable = self._usable(market)
        prices = {s: float(q.close) for s, q in usable.items()}
        stuck = self._stuck(usable)
        _, marked = self._gate_marks(stuck)
        equity = float(self.cash()) + sum(prices.get(s, 0.0) * q for s, q in held.items())
        equity += sum(float(marked[s] * v.quantity) for s, v in stuck.items())
        safe = self.config.kill_switch.safe_etf
        unpriced = sorted(s for s, q in held.items() if q > 0 and s != safe and s not in prices)
        if unpriced:
            self.alert(f"drawdown: no price for {', '.join(unpriced)}, still selling down")
        cap = float(market.running_share) / 2
        stuck_value = sum(float(v.last * v.quantity) for s, v in stuck.items() if s != safe)
        room = max(cap * equity - stuck_value, 0.0)  # stuck names count in full against the cap
        sells = rung_sells(
            {s: q for s, q in held.items() if s in prices},
            prices,
            equity=room / cap if cap > 0 else 0.0,
            cap=cap,
            safe=safe,
        )
        if not sells and not unpriced:
            self.journal.put("rung", "active")
        return [(s, -q) for s, q in sells.items()]

    def _waives(self, plan: BuildPlan, held: Mapping[str, int]) -> bool:
        return waives_turnover(
            plan.kind,
            plan.targets,
            held,
            etfs=self.config.instruments.allowed_etfs,
            min_names=self.config.position.min_holdings_momentum_sleeve,
        )

    def _lapse(self, plan: BuildPlan) -> None:
        unfilled = plan.unfilled(self.positions())
        self._save_plan(None)
        if unfilled:
            self.alert(f"plan lapsed: unfilled {unfilled}")

    def work_plan(self, market: MarketContext) -> list[OrderRecord]:
        """This evening's orders towards the plan, sells first. Running it twice for one trade date
        sends nothing new."""
        self._since_halt()
        self._sync_restarts()  # a restart clears the rung before it is read
        selling = self.rung() == "selling" and not self.switch.status().halted
        if selling and (forced := self._rung_orders(market)):  # exempt from the turnover limit
            return self.submit(
                [Intent(s, "sell", -q, gate.FORCED_ORIGIN) for s, q in forced], market
            )
        plan = self.plan()
        if plan is None:
            return self.submit([], market)
        if plan.expired:
            self._lapse(plan)
            return self.submit([], market)
        held = self.positions()
        orders = plan.orders(held)
        if not orders:
            self._save_plan(None)
        elif not self._waives(plan, held):
            prices = {s: float(q.close) for s, q in market.quotes.items()}
            worth = sum(prices.get(s, 0.0) * q for s, q in held.items())
            orders = limit_sells(
                orders,
                prices,
                equity=float(self.cash()) + worth,
                limit=float(self.config.portfolio.max_daily_turnover_fraction),
            )
        intents = [Intent(s, "buy" if q > 0 else "sell", abs(q)) for s, q in orders]
        return self.submit(intents, market)

    # -- the kill switch --------------------------------------------------------------------

    def _cancel_strategy_orders(self) -> None:
        self._save_plan(None)  # a halt ends the plan
        self._cancel_resting("kill_switch")

    def _cancel_resting(self, why: str) -> None:
        """Cancel the strategy orders at the broker. The broker ignores a repeated client id, so a
        name whose order was replaced trades again from the next session."""
        for order in self.journal.orders():
            if order.status not in WORKING or order.origin == gate.KILL_ORIGIN:
                continue
            at_broker = order.status == "open" or self.adapter.lookup(order.client_id) is not None
            self.adapter.cancel(order.client_id)
            if at_broker:  # one in doubt stays in doubt
                self.journal.save_order(replace(order, status="cancelled", reasons=(why,)))

    def _cancel_ex_dates(self, market: MarketContext) -> None:
        """Cancel what was sent before a stock's ex-date was known (rules rewrite, fix 13)."""
        for order in self.journal.orders():
            today = order.status in WORKING and order.trade_date == market.trade_date
            if today and order.symbol in market.ex_dates:
                at_broker = order.status == "open" or self.adapter.lookup(order.client_id)
                self.adapter.cancel(order.client_id)
                if at_broker:  # one in doubt stays in doubt
                    done = replace(order, status="cancelled", reasons=("ex_date",))
                    self.journal.save_order(done)

    def _trip(self, trigger: str, detail: str, *, again: bool = False) -> None:
        """Halt and, even if the halt cannot be saved, cancel the resting strategy orders."""
        status = self.switch.status()
        try:
            if again or not (status.halted and trigger in status.reason):
                self.switch.trip(trigger, detail, now=self.clock())
                self.alert(f"KILL SWITCH ({trigger}): {detail}")
        except KillSwitchError as error:
            self._stopped = str(error)
            self.alert(f"STOP: {error}")
            self._cancel_strategy_orders()
            raise
        self._cancel_strategy_orders()

    def _errors(self) -> int:
        """Strategy order errors in a row. At the limit the switch is halted here if a crash kept
        it from being halted when the last one was counted."""
        count = int(self.journal.get("order_errors") or 0)
        if count < self.config.orders.max_order_errors_before_halt:
            return count
        if not self.journal.get("error_halt"):
            self._trip("order_errors", f"{count} in a row")
            self.journal.put("error_halt", "1")
        elif not self.switch.status().halted:  # a person restarted it
            self._clear_errors()
            return 0
        return count

    def _clear_errors(self) -> None:
        self.journal.put("order_errors", "0")
        self.journal.put("error_halt", "")

    def kill(self, trigger: str, detail: str, market: MarketContext) -> list[OrderRecord]:
        """Halt, cancel what is resting, sell to the safe ETF through the gate. The disaster stops
        stay until their positions are sold."""
        self._trip(trigger, detail)
        self._recover()
        return self._fire(market)

    def _working_strategy_orders(self) -> list[OrderRecord]:
        return [
            o for o in self.journal.orders() if o.status in WORKING and o.origin != gate.KILL_ORIGIN
        ]

    def _fire(self, market: MarketContext) -> list[OrderRecord]:
        """Carry out a halt. Run again each evening until the switch is restarted, as an unfilled
        sell expires with its session."""
        self.journal.put("firing", "1")
        working = self._working_strategy_orders()
        self._cancel_strategy_orders()
        book = self.ledger()
        holdings = {s: gate.Position(q, book.average_price(s)) for s, q in book.positions().items()}
        plan = fire_plan(
            self.config,
            holdings,
            [gate.Order(o.symbol, o.side, o.quantity, o.limit_price) for o in working],
            self.switch.status().triggers,
        )
        self.alert(plan.alert)
        if plan.sell:
            self.journal.put("killed", "1")
        intents = [Intent(s, "sell", q, gate.KILL_ORIGIN) for s, q in plan.sell.items()]
        quote = market.quotes.get(plan.buy) if plan.buy else None
        if plan.buy and quote is not None:
            limit = limit_price(quote.close, "buy", self.config)
            quantity = int(book.cash / (limit * (1 + cost_rates()[1])))
            if quantity > 0:
                intents.append(Intent(plan.buy, "buy", quantity, gate.KILL_ORIGIN, limit))
        return self._submit(intents, market)

    # -- the evening ------------------------------------------------------------------------

    def gate_state(self, market: MarketContext) -> gate.GateState:
        """What the gate sees. A close that is not verified is left out: it prices nothing.
        Resting disaster stops are not orders here."""
        book = self.ledger()
        sessions = self.journal.sessions()
        traded = sum(
            (
                f.price * f.quantity
                for kind, data in self.journal.events()
                if kind == "fill" and (f := fill_from(data)).session == market.trade_date
            ),
            Decimal(0),
        )
        usable = self._usable(market)
        stuck = self._stuck(usable)
        bad, marked = self._gate_marks(stuck)
        plan, held = self.plan(), book.positions()
        build = None if plan is None else gate.Build(plan.targets, self._waives(plan, held))
        return gate.GateState(
            config=self.config,
            now=self.clock(),
            trade_date=market.trade_date,
            last_session=market.last_session,
            holdings_session=max(sessions, default=market.last_session),
            pending_sessions=market.pending_sessions,
            unchecked_sessions=market.unchecked_sessions,
            mode=self.mode,
            graduated=False,
            kill=self.switch.status(),
            reconciled=not self.reconcile(),
            order_errors=self._errors(),
            cash=book.cash,
            equity_peak=self.peak(),
            holdings={
                s: gate.Position(q, book.average_price(s)) for s, q in book.positions().items()
            },
            open_orders=tuple(
                gate.Order(o.symbol, o.side, o.quantity, o.limit_price, origin=o.origin)
                for o in self.journal.orders()
                if o.status in WORKING
            ),
            turnover_used=traded,
            quotes=usable,
            instruments=market.instruments,
            flags=market.flags,
            atr=market.atr,
            covariance=market.covariance,
            costs=self.costs,
            build=build,
            running_share=market.running_share,
            rung_active=bool(self.rung()),
            stuck={s: (v.last, marked[s]) for s, v in stuck.items()},
            stressed=bad,
        )

    def _unverified(self, market: MarketContext, symbol: str) -> str | None:
        if market.check.session != market.last_session:
            return f"the close check is for {market.check.session}"
        return market.check.reason(symbol)

    def _recover(self) -> None:
        """Orders written but not known to have arrived. One the broker cannot vouch for is left
        `pending` and never sent again."""
        for order in self.journal.orders():
            if order.status != "pending":
                continue
            if self.adapter.lookup(order.client_id) is not None:
                self.journal.save_order(replace(order, status="open"))
            elif self.adapter.dedupes_client_ids:
                self.journal.save_order(replace(order, status="not_sent"))
            else:
                self.alert(f"order {order.client_id} is in doubt: check it by hand")

    def _alert_unchecked(self, sessions: int | None) -> None:
        if sessions == 0:
            return
        count = "an unknown number of" if sessions is None else str(sessions)
        now = (
            "no buys and no sells until they are checked; nothing is halted or sold, and the "
            "disaster stops stay"
            if sessions is None or sessions >= UNCHECKED_LIMIT
            else f"trading goes on; at {UNCHECKED_LIMIT} sessions buys and sells stop"
        )
        self.alert(f"closing prices unchecked for {count} session(s): {now}")

    def submit(self, intents: Sequence[Intent], market: MarketContext) -> list[OrderRecord]:
        """Send what the gate approves of `intents`, all judged as one batch. An order already
        sent (same day, symbol, side and origin) is returned as it stands. While the switch is
        halted no strategy order goes, resting ones are cancelled, and a book that holds stocks or
        had orders resting is moved to the safe ETF."""
        if self._stopped:
            raise KillSwitchError(self._stopped)
        self._errors()
        self._since_halt()
        if problems := self.reconcile():
            self._trip("reconciliation_mismatch", "; ".join(problems))
        pending = market.pending_sessions
        if pending is None or pending > self.config.data.max_pending_sessions_to_catch_up:
            self._trip("stale_data", f"{pending} sessions pending")
        self._recover()
        self._alert_unchecked(market.unchecked_sessions)
        if not self.switch.status().halted:
            self.journal.put("firing", "")
        elif (
            self.journal.get("firing")
            or self._working_strategy_orders()
            or set(self.positions()) - {self.config.kill_switch.safe_etf}
        ):
            self._fire(market)
        return self._submit(intents, market)

    def _submit(self, intents: Sequence[Intent], market: MarketContext) -> list[OrderRecord]:
        if self._stopped:
            raise KillSwitchError(self._stopped)
        self._cancel_ex_dates(market)
        market = self._last_closes(intents, market)
        halted = self.switch.status().halted

        records: dict[int, OrderRecord] = {}
        fresh: dict[int, OrderRecord] = {}
        seen: set[str] = set()
        for index, intent in enumerate(intents):
            record = self._draft(intent, market)
            existing = self.journal.order(record.client_id)
            if record.client_id in seen:
                records[index] = replace(record, status="refused", reasons=("duplicate_intent",))
            elif existing is not None and existing.status not in RETRYABLE:
                records[index] = existing
            elif halted and intent.origin != gate.KILL_ORIGIN:  # strategies are stopped
                records[index] = replace(record, status="refused", reasons=("kill_switch_halted",))
                self.journal.save_order(records[index])
            elif intent.symbol in market.ex_dates:  # no order at all (rules rewrite, fix 13)
                records[index] = replace(record, status="refused", reasons=("ex_date",))
                self.journal.save_order(records[index])
                self.alert(f"no order for {intent.symbol}: {market.trade_date} is its ex-date")
            elif reason := self._unverified(market, intent.symbol):
                records[index] = replace(
                    record, status="refused", reasons=(f"unverified_close:{reason}",)
                )
                self.journal.save_order(records[index])
                self.alert(f"no order for {intent.symbol}: unverified close ({reason})")
            else:
                fresh[index] = record
            seen.add(record.client_id)

        if fresh:
            self._gate_and_send(fresh, market, records)
        return [records[i] for i in range(len(intents))]

    def _draft(self, intent: Intent, market: MarketContext) -> OrderRecord:
        quote = market.quotes.get(intent.symbol)
        close = quote.close if quote else None
        limit = intent.limit_price
        if limit is None:
            side: Side = "buy" if intent.side == "buy" else "sell"
            # with no close there is no limit: zero is refused by the gate
            limit = limit_price(close, side, self.config) if close else Decimal(0)
            if close and side == "sell" and intent.origin != "strategy":  # a forced exit
                band = _band(market, intent.symbol) or gate.FORCED_BAND
                limit = band_limit(close, min(band, gate.FORCED_BAND), buying=False)
        return OrderRecord(
            client_order_id(market.trade_date, intent.symbol, intent.side, intent.origin),
            market.trade_date,
            intent.symbol,
            intent.side,
            intent.origin,
            intent.quantity,
            limit,
            close,
            self.tag,
            "not_sent",
        )

    def _gate_and_send(
        self,
        fresh: Mapping[int, OrderRecord],
        market: MarketContext,
        records: dict[int, OrderRecord],
    ) -> None:
        orders = [
            gate.Order(o.symbol, o.side, o.quantity, o.limit_price, origin=o.origin)
            for o in fresh.values()
        ]
        result = gate.check(orders, self.gate_state(market))
        verdicts = [*result.approved, *result.trimmed, *result.rejected]
        by_order = {(v.order.symbol, v.order.side, v.order.origin): v for v in verdicts}
        # sells first: should the run stop part way, the exits have gone
        for index, record in sorted(fresh.items(), key=lambda item: item[1].side != "sell"):
            verdict = by_order[record.symbol, record.side, record.origin]
            if not verdict.quantity:
                records[index] = replace(record, status="refused", reasons=verdict.reasons)
            elif self._no_send:
                records[index] = replace(record, status="refused", reasons=("order_errors",))
            elif record.origin != gate.KILL_ORIGIN and self.switch.status().halted:
                records[index] = replace(record, status="refused", reasons=("kill_switch_halted",))
            else:
                sized = replace(record, quantity=verdict.quantity, reasons=verdict.reasons)
                self._send(sized, retry=self._narrower(sized, market))
                continue
            self.journal.save_order(records[index])
        for index, record in fresh.items():  # a halt part way cancels what went before it
            stored = self.journal.order(record.client_id)
            assert stored is not None  # every branch above saves it
            records[index] = stored

    def _narrower(self, record: OrderRecord, market: MarketContext) -> OrderRecord | None:
        """A forced sell to try at 2% if the broker rejects it and its band is unknown."""
        forced = record.side == "sell" and record.origin != "strategy"
        if not forced or _band(market, record.symbol) or not record.decision_close:
            return None
        limit = band_limit(record.decision_close, gate.FORCED_RETRY_BAND, buying=False)
        return replace(record, limit_price=limit)

    def _send(self, record: OrderRecord, *, retry: OrderRecord | None = None) -> None:
        while not gate.may_send(self._sent, self.clock(), self.config):
            self.sleep(_WAIT)
        record = replace(record, status="pending")
        self.journal.save_order(record)  # before the send: see the journal's docstring
        order = SentOrder(
            record.client_id,
            record.trade_date,
            record.symbol,
            record.side,
            record.quantity,
            record.limit_price,
            record.tag,
        )
        self._sent.append(self.clock())
        try:
            self.adapter.send(order)
        except AdapterRejected as error:
            if retry is not None:
                if retry.origin != gate.KILL_ORIGIN and self.switch.status().halted:
                    self.journal.save_order(
                        replace(record, status="refused", reasons=("kill_switch_halted",))
                    )
                    return
                self.alert(f"order {record.client_id} rejected ({error}): retrying at 2%")
                self._send(retry)
                return
            self._failed(replace(record, status="error", reasons=(f"rejected: {error}",)), error)
        except AdapterUnknown as error:
            self._failed(record, error)  # stays pending: in doubt
        else:
            self.journal.save_order(replace(record, status="open"))
            if record.origin == gate.KILL_ORIGIN:
                self._kill_errors = 0
            else:
                self._clear_errors()

    def _failed(self, record: OrderRecord, error: Exception) -> None:
        """Count it. At the limit nothing more is sent in this run."""
        self.journal.save_order(record)
        self.alert(f"order {record.client_id} failed: {record.status}: {error}")
        limit = self.config.orders.max_order_errors_before_halt
        if record.origin == gate.KILL_ORIGIN:  # already halted: retried on a later run
            self._kill_errors += 1
            self._no_send = self._no_send or self._kill_errors >= limit
            return
        count = self._errors() + 1
        self.journal.put("order_errors", str(count))
        if count >= limit:
            self._no_send = True
            self._errors()  # halts

    # -- after the session --------------------------------------------------------------------

    def settle(self, data: SessionData, atr: Mapping[str, float]) -> SessionReport:
        """Book one session, then reconcile, mark the book and set the stops. Running it again
        returns the first report. `atr` is in the session's prices."""
        done = self.journal.sessions()
        if data.session not in done:
            if done and (before := self.previous_session(data.session)) > max(done):
                raise ValueError(f"settle {before} first: it has not been settled")
            if data.session < max(done, default=date.min):
                raise ValueError(f"{data.session} is before a settled session")
            if late := [
                o.client_id
                for o in self.journal.orders()
                if o.status in WORKING and o.trade_date < data.session
            ]:
                raise ValueError(f"settle the earlier session first: {late}")
            self._errors()
            self._since_halt()
            self._sync_restarts()  # before this session is recorded: a reset takes the one before
            if self._stopped or self.switch.status().halted:
                self._cancel_strategy_orders()  # nothing of a strategy fills under a halt
            execution = self.adapter.execute(data)
            with self.journal.transaction():
                self._record(data, execution, atr)
        report = self._report(data.session, self.journal.sessions()[data.session])
        self.adapter.sync_stops(
            {s: GttStop(q, t, c) for s, (q, t, c) in self.journal.stops().items()}
        )
        marker = f"after:{data.session}"
        if not self.journal.get(marker):  # also after a crash between the record and here
            self._after(report)
            self.journal.put(marker, "1")
        return report

    def _record(self, data: SessionData, execution: Execution, atr: Mapping[str, float]) -> None:
        day = data.session
        book = self.ledger()
        split = {s for s, bar in data.bars.items() if bar.ratio != 1}
        for symbol in sorted(split & set(book.positions())):
            bar = data.bars[symbol]
            payload = {"symbol": symbol, "ratio": str(bar.ratio), "open": str(bar.open)}
            self.journal.add_event("split", payload)
        stops = self.journal.stops()
        for fill in execution.fills:
            self.journal.add_event("fill", fill_to(fill))
        ratios = {s: data.bars[s].ratio for s in split}
        self._record_orders(day, execution, stops, ratios)
        # a strategy has bought again: the book a kill sold is no longer being rebuilt
        if any(f.side == "buy" and "-S-" in f.client_id for f in execution.fills):
            self.journal.put("killed", "")
        if (plan := self.plan()) is not None:
            plan = plan.worked()  # one session of the five has passed
            for symbol, ratio in ratios.items():
                plan = plan.split(symbol, ratio)
            stopped = (f.symbol for f in execution.fills if f.client_id.startswith("gtt-"))
            self._save_plan(plan.without(*stopped))  # not bought back before the next rebalance
        settlement = day_settlement(execution.fills, day, self.costs)
        if settlement.total:
            self.journal.add_event("dp", {"amount": str(settlement.total)})
        notes = [*execution.notes, *self._record_stops(data, execution.fills, stops, atr)]

        book = self.ledger()
        unverified = []
        for symbol in sorted({*book.positions(), *(f.symbol for f in execution.fills)}):
            reason = (
                data.check.reason(symbol)
                if data.check.session == day
                else f"the close check is for {data.check.session}"
            )
            if reason:
                unverified.append(f"{symbol}: {reason}")
        equity, marks, bad = self._value(data, unverified)
        # a session whose only gaps are names that did not trade still sets the peak
        doubtful = bad or data.check.session != day
        doubtful = doubtful or any(
            data.check.reason(s)
            for s in {*book.positions(), *(f.symbol for f in execution.fills)}
            if s in data.bars
        )
        assumed = {line for f in execution.fills for line in f.charges.assumed}
        self.journal.save_session(
            day,
            {
                "fills": [fill_to(f) for f in execution.fills],
                "expired": dict(execution.expired),
                "dp_charge": str(settlement.total),
                "equity": str(equity),
                "marks": marks,
                "stressed": bad,
                "doubtful": doubtful,
                "unverified": unverified,
                "assumed": sorted(assumed | set(settlement.assumed)),
                "mismatches": list(self.reconcile()),
                "notes": notes,
            },
        )

    def _value(
        self, data: SessionData, unverified: list[str]
    ) -> tuple[Decimal, dict[str, tuple[str, int, str, bool]], bool]:
        """Equity at this session's close, what each holding was priced from, and whether too much
        of the book was unpriced to trust it. Names marked by rule are added to `unverified`."""
        book, prior = self.ledger(), self._marks()
        priced, stuck, marks = book.cash, {}, {}
        for symbol, quantity in book.positions().items():
            bar = data.bars.get(symbol)
            old = prior.get(symbol)
            last = old[0] / (bar.ratio if bar else Decimal(1)) if old else None
            verified = data.check.session == data.session and data.check.reason(symbol) is None
            if bar and verified:
                priced += bar.close * quantity
                marks[symbol] = (str(bar.close), 0, "", True)
                continue
            known = bool(old and old[3])
            if last is None:  # never verified since it was bought: its cost is the best we have
                last = book.average_price(symbol)
            missed = 0 if bar else (old[1] if old else 0) + 1
            cause = UNVERIFIED if bar else MERGED if symbol in data.merged else UNKNOWN
            stuck[symbol] = Stuck(quantity, last, cause, missed)
            marks[symbol] = (str(last), missed, cause, known)
            if not bar:
                unverified.append(f"{symbol}: no close, marked as {cause}")
        full = priced + sum((v.last * v.quantity for v in stuck.values()), Decimal(0))
        bad = stressed(stuck, equity=full)
        marked = sum((equity_price(v, bad=bad) * v.quantity for v in stuck.values()), Decimal(0))
        return priced + marked, marks, bad

    def _record_orders(
        self,
        day: date,
        execution: Execution,
        stops: Mapping[str, tuple[int, float, Decimal]],
        ratios: Mapping[str, Decimal],
    ) -> None:
        by_order: dict[str, list[Fill]] = {}
        for fill in execution.fills:
            by_order.setdefault(fill.client_id, []).append(fill)
        for order in self.journal.orders():
            if order.trade_date != day or order.status not in WORKING | {"cancelled"}:
                continue
            fills = by_order.pop(order.client_id, [])
            if order.status == "cancelled":
                if not fills:
                    continue
                self.alert(f"{order.client_id} filled before it could be cancelled")
            filled = sum(f.quantity for f in fills)
            status = "filled" if filled == order.quantity else "partial" if filled else "expired"
            reason = execution.expired.get(order.client_id)
            self.journal.save_order(
                self._with_fills(
                    replace(order, status=status, reasons=(reason,) if reason else order.reasons),
                    fills,
                    ratios,
                )
            )
        for client_id, fills in by_order.items():
            fill = fills[0]
            if not client_id.startswith("gtt-"):
                self.journal.add_event("problem", {"detail": f"fill of unknown order {client_id}"})
                continue
            _, trigger, close = stops.get(fill.symbol, (0, 0.0, None))
            record = OrderRecord(
                client_id,
                day,
                fill.symbol,
                fill.side,
                "gtt",
                sum(f.quantity for f in fills),
                Decimal(str(trigger)),
                close,
                self.tag,
                "filled",
            )
            self.journal.save_order(self._with_fills(record, fills, ratios))

    def _with_fills(
        self, order: OrderRecord, fills: list[Fill], ratios: Mapping[str, Decimal]
    ) -> OrderRecord:
        """The fill price and implementation shortfall: a positive shortfall is a cost."""
        filled = sum(f.quantity for f in fills)
        if not filled:
            return order
        price = sum((f.price * f.quantity for f in fills), Decimal(0)) / filled
        shortfall = None
        if order.decision_close:
            sign = 1 if order.side == "buy" else -1
            close = order.decision_close / ratios.get(order.symbol, Decimal(1))  # in new shares
            shortfall = (sign * (price / close - 1) * _BPS).quantize(Decimal("0.01"))
        return replace(order, filled_quantity=filled, fill_price=price, shortfall_bps=shortfall)

    def _record_stops(
        self,
        data: SessionData,
        fills: Sequence[Fill],
        before: Mapping[str, tuple[int, float, Decimal]],
        atr: Mapping[str, float],
    ) -> list[str]:
        """The disaster stop of every holding: set from the average entry on a day with a buy,
        kept (rescaled for a split) otherwise, as the backtest does."""
        book = self.ledger()
        bought = {f.symbol for f in fills if f.side == "buy"}
        stops, notes = {}, []
        for symbol, quantity in book.positions().items():
            bar = data.bars.get(symbol)
            old = before.get(symbol)
            trigger = None
            if symbol in bought:
                value = atr.get(symbol)
                if value is not None and value >= 0 and value != float("inf"):
                    entry = float(book.average_price(symbol))
                    trigger = gate.disaster_stop_for(entry, value, self.config)
            elif old:
                trigger = old[1] / float(bar.ratio) if bar else old[1]
            reference = bar.close if bar else (old[2] if old else None)
            if trigger is None or reference is None:
                notes.append(f"no disaster stop for {symbol}: no ATR")
                continue
            stops[symbol] = (quantity, trigger, reference)
        self.journal.replace_stops(stops)
        return notes

    def _report(self, day: date, raw: Mapping[str, object]) -> SessionReport:
        equity = raw["equity"]
        return SessionReport(
            day,
            tuple(fill_from(f) for f in raw["fills"]),  # type: ignore[attr-defined]
            dict(raw["expired"]),  # type: ignore[call-overload]
            Decimal(str(raw["dp_charge"])),
            None if equity is None else Decimal(str(equity)),
            tuple(raw["unverified"]),  # type: ignore[arg-type]
            tuple(raw["assumed"]),  # type: ignore[arg-type]
            tuple(raw["mismatches"]),  # type: ignore[arg-type]
            tuple(raw["notes"]),  # type: ignore[arg-type]
            bool(raw.get("stressed", False)),
        )

    def _after(self, report: SessionReport) -> None:
        for note in report.notes:
            self.alert(note)
        if (plan := self.plan()) and plan.expired:
            self._lapse(plan)
        if report.unverified:
            self.alert(f"UNVERIFIED {report.session}: {'; '.join(report.unverified)}")
        if report.mismatches:
            self._trip("reconciliation_mismatch", "; ".join(report.mismatches))
        if report.stressed:  # the ladder below judges the book at those last prices
            self.alert(f"unpriced holdings on {report.session}: last prices used, stop buys")
        if report.equity is None:
            return
        reference = self.lifetime_reference()
        if report.equity <= (1 - LIFETIME_DRAWDOWN) * reference:
            detail = f"lifetime: equity {report.equity}, reference {reference}: needs a review"
            self._trip("drawdown_ladder", detail, again=not self.switch.status().lifetime)
            return
        peak = max(self.peak(), report.equity)
        rung = gate.ladder_rung(report.equity, peak, self.config)
        if rung == "halve_exposure" and not self.rung():
            with self.journal.transaction():
                self.journal.put("rung", "selling")
                self._save_plan(None)  # every risky name is being sold: none is bought back
            self.alert(f"drawdown: selling down to half the running share (equity {report.equity})")
        if rung == "kill_switch":
            self._trip("drawdown_ladder", f"equity {report.equity} from a peak of {peak}")
        elif rung:
            self.alert(f"drawdown: {rung} (equity {report.equity}, peak {peak})")
