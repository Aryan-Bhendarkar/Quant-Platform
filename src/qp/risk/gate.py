"""PROTECTED. The pre-trade gate (system spec 6): every order passes `check` or is not sent.

`check(orders, state)` is pure: it reads no file and no clock, only its arguments. A missing or
unusable input rejects; nothing here assumes a value for it.

Two kinds of rule. Every order: the state can be trusted, delivery limit order for the next open,
a price within the band of the last close, sells within what is held (no shorts). Buys only: all
the rest. A rule for buys never blocks or shrinks a sell.

Money is `Decimal`. Caps count holdings at the last close, buys at their limit price, and give no
credit for sells not yet filled: neither their room nor their cash. Buys over a limit are shrunk
pro rata (never below what fits), so the order of `orders` does not matter; the order of the sells
matters only when they ask for more than is held.

Rules that are not checks on one batch: `may_send` (order rate, call before each send),
`disaster_stop_for` (the GTT of a filled buy). The no-trade band and the tax-aware hold are
portfolio construction (`qp.decision.portfolio`): a gate could only enforce them by holding back
sells.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import NamedTuple

import numpy as np

from qp.decision.stops import disaster_stop_price
from qp.risk.config import RiskConfig
from qp.risk.killswitch import KillStatus, Observations, evaluate
from qp.risk.marks import UNCHECKED_LIMIT
from qp.validation.costs import CostsConfig, CostsError, charges, etf_instrument

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE_KNOWN = time(16, 30)  # IST: the official close of a session is known (ADR 0006)
SESSION_OPEN = time(9, 15)
MAX_GAP_DAYS = 10  # calendar days; NSE is never shut this long
SEGMENT, CHARGES_SEGMENT, DELIVERY, VARIETY = "NSE_EQ", "NSE_EQ_DELIVERY", "CNC", "AMO"
KILL_ORIGIN = "kill_switch"
FORCED_ORIGIN = "forced"  # a hard exit or the -15% sell-down
# A forced sell may be limited this far below the close (rules rewrite, fix 12), or the stock's
# band if tighter; 2% is the retry when the band is unknown and the broker rejects the first.
FORCED_BAND = Decimal("0.05")
FORCED_RETRY_BAND = Decimal("0.02")
# REG_IND flag names (`qp.data.risk_flags`) that bar a buy. Which of the others should is the
# owner's decision.
BLOCKING_FLAGS = frozenset(
    {
        "gsm_stage",
        "asm_long_term",
        "asm_short_term",
        "esm",
        "irp",
        "encumbrance_gt_50pct",
        "bz_sz_series",
        "series",
        "status",
    }
)
_ZERO = Decimal(0)
RUNG_LIFT = Decimal("0.12")  # the -15% rung lifts at a rebalance under this (rules rewrite, fix 7)
PSD_ERROR = 1e-9  # annualised variance: floating-point noise in an estimate


@dataclass(frozen=True)
class Order:
    symbol: str
    side: str  # "buy" or "sell"
    quantity: int
    limit_price: Decimal
    order_type: str = "LIMIT"
    segment: str = SEGMENT
    product: str = DELIVERY
    variety: str = VARIETY
    origin: str = "strategy"  # or "kill_switch" or "forced"


@dataclass(frozen=True)
class Position:
    quantity: int
    avg_cost: Decimal | None  # in the same price basis as the quote


@dataclass(frozen=True)
class Quote:
    close: Decimal
    session: date


@dataclass(frozen=True)
class Instrument:
    kind: str  # "share" or "etf"
    sector: str | None
    # an ETF's sleeve's `capital_share`, its weight cap. The safe ETF has none.
    cap: Decimal | None = None


@dataclass(frozen=True)
class FlagCheck:
    """One answer of `qp.data.risk_flags.flagged_symbols`: what was asked, and who is flagged."""

    trade_date: date
    names: frozenset[str]
    universe: frozenset[str]
    flagged: frozenset[str]


@dataclass(frozen=True)
class Covariance:
    """Annualised covariance of daily returns, estimated with data up to `session`."""

    session: date
    symbols: tuple[str, ...]
    matrix: tuple[tuple[float, ...], ...]


@dataclass(frozen=True)
class Build:
    """The open build plan (`qp.decision.plan`), as far as the gate needs it."""

    targets: Mapping[str, int]  # shares to hold of each name
    waive_turnover: bool  # a first build, a restart, or a book under the minimum of names


@dataclass(frozen=True, kw_only=True)
class GateState:
    """Everything a decision rests on. No field has a default: unknown is passed as `None`."""

    config: RiskConfig | None  # `qp.risk.config.load().config`
    now: datetime
    trade_date: date  # the session at whose open the orders fill
    last_session: date  # the last completed session, from the NSE calendar
    holdings_session: date | None  # the session the holdings and cash are reconciled to
    # completed sessions, up to and including `last_session`, that the daily run has not yet
    # processed. Buys need 0; exits go through up to the catch-up limit.
    pending_sessions: int | None
    # sessions in a row with a held close still unchecked (`qp.risk.marks`); None is unknown
    unchecked_sessions: int | None
    mode: str  # "paper" or "live"
    graduated: bool  # live capital may rise from the initial to the maximum
    kill: KillStatus | None  # `KillSwitch.status()`
    reconciled: bool | None
    order_errors: int | None  # in a row
    cash: Decimal | None  # settled, spendable now
    equity_peak: Decimal | None
    holdings: Mapping[str, Position] | None
    # ordinary orders sent and not yet filled. Broker-side GTT disaster stops must NOT be listed:
    # a resting stop would count as a pending sell and block the exit of its position.
    open_orders: Sequence[Order] | None
    turnover_used: Decimal | None  # value already filled for `trade_date`
    quotes: Mapping[str, Quote] | None
    instruments: Mapping[str, Instrument] | None
    flags: FlagCheck | None
    atr: Mapping[str, float] | None
    covariance: Covariance | None
    costs: CostsConfig | None
    build: Build | None  # `None` if no plan is open
    running_share: Decimal  # the running sleeves' total `capital_share`
    rung_active: bool  # the -15% rung has latched and not yet lifted
    # holdings with no usable quote: (last price, for the caps; marked price, for equity)
    stuck: Mapping[str, tuple[Decimal, Decimal]]
    stressed: bool  # too much of the book is unpriced for an unknown reason (`qp.risk.marks`)


@dataclass(frozen=True)
class Verdict:
    order: Order
    quantity: int  # what may be sent; 0 if rejected
    reasons: tuple[str, ...]

    @property
    def sendable(self) -> Order | None:
        return replace(self.order, quantity=self.quantity) if self.quantity else None


class GateResult(NamedTuple):
    approved: tuple[Verdict, ...]
    trimmed: tuple[Verdict, ...]
    rejected: tuple[Verdict, ...]


def may_send(sent: Sequence[datetime], now: datetime, config: RiskConfig) -> bool:
    """Whether one more order may go to the broker at `now`, given when the others went."""
    if now.tzinfo is None or any(t.tzinfo is None or t > now for t in sent):
        return False
    recent = sum(1 for t in sent if now - t < timedelta(seconds=1))
    return recent < config.orders.max_orders_per_second


def disaster_stop_for(entry_price: float, atr: float, config: RiskConfig) -> float:
    stop = config.disaster_stop
    return disaster_stop_price(
        entry_price,
        atr,
        atr_multiple=float(stop.atr_multiple),
        min_distance=float(stop.min_distance),
        max_distance=float(stop.max_distance),
    )


def ladder_rung(equity: Decimal, peak: Decimal, config: RiskConfig) -> str | None:
    """The deepest drawdown ladder action `equity` has reached from `peak`."""
    drawdown = 1 - equity / max(peak, equity)
    reached = [r.action for r in config.drawdown_ladder if drawdown >= r.drawdown]
    return reached[-1] if reached else None


def rung_on(state: GateState, book_equity: Decimal | None, config: RiskConfig) -> bool:
    """Whether exposure is held to half the running share: latched, or reached just now."""
    if state.rung_active:
        return True
    if book_equity is None or not _money(state.equity_peak):
        return False
    assert state.equity_peak is not None
    return ladder_rung(book_equity, state.equity_peak, config) == "halve_exposure"


def _money(value: object, *, zero: bool = False) -> bool:
    """A finite Decimal above zero (or equal to it, with `zero`). Floats are not money."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    return value >= 0 if zero else value > 0


def _share_of_book(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and 0 < value <= 1


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fresh_close(state: GateState, symbol: str) -> Decimal | None:
    quote = (state.quotes or {}).get(symbol)
    if quote is None or quote.session != state.last_session or not _money(quote.close):
        return None
    return quote.close


def _global_reasons(state: GateState, config: RiskConfig) -> list[str]:
    """Why nothing at all may be sent, not even an exit."""
    out = []
    if state.now.tzinfo is None:
        out.append("bad_clock")
    else:
        if state.now < datetime.combine(state.last_session, CLOSE_KNOWN, IST):
            out.append("last_close_not_known")
        if state.now >= datetime.combine(state.trade_date, SESSION_OPEN, IST):
            out.append("trade_session_not_ahead")
    if not 0 < (state.trade_date - state.last_session).days <= MAX_GAP_DAYS:
        out.append("stale_data")
    pending = state.pending_sessions
    if not _count(pending) or pending > config.data.max_pending_sessions_to_catch_up:  # type: ignore[operator]
        out.append("too_many_pending_sessions")
    if state.holdings is None:
        out.append("holdings_unknown")
    if state.holdings_session != state.last_session:
        out.append("stale_state")
    orders = state.open_orders
    if orders is None or not all(
        o.side in ("buy", "sell") and _count(o.quantity) and o.quantity and _money(o.limit_price)
        for o in orders
    ):
        out.append("open_orders_unknown")
    if state.reconciled is not True:
        out.append("unreconciled")
    return out


def _order_reasons(order: Order, state: GateState, config: RiskConfig) -> list[str]:
    """The rules every order meets, buy or sell."""
    if order.side not in ("buy", "sell"):
        return ["bad_side"]
    out = []
    if order.order_type != config.orders.type:
        out.append("not_a_limit_order")
    if order.segment not in config.instruments.allowed_segments:
        out.append("segment_not_allowed")
    if order.product != DELIVERY:
        out.append("not_delivery")
    if order.variety != VARIETY:
        out.append("not_next_open")
    if not _count(order.quantity) or not order.quantity:
        out.append("bad_quantity")
    close = _fresh_close(state, order.symbol)
    if close is None:
        out.append("no_fresh_price")
    unchecked = state.unchecked_sessions
    checked = _count(unchecked) and unchecked < UNCHECKED_LIMIT  # type: ignore[operator]
    if order.origin != KILL_ORIGIN and not checked:  # no buys and no sells, and no halt
        out.append("unchecked_prices")
    band = config.orders.max_price_deviation_from_last_close
    forced = order.side == "sell" and order.origin in (KILL_ORIGIN, FORCED_ORIGIN)
    if not _money(order.limit_price):
        out.append("bad_limit_price")
    elif close is not None:
        below = max(band, FORCED_BAND) if forced else band
        if not close * (1 - below) <= order.limit_price <= close * (1 + band):
            out.append("price_outside_band")
    return out


class _Book:
    """The book before any new buy: holdings at the last close, less the sells of this batch."""

    def __init__(self, state: GateState, config: RiskConfig, sells: Mapping[str, int]) -> None:
        self.state, self.config = state, config
        self.safe = config.kill_switch.safe_etf
        holdings = state.holdings or {}
        open_orders = state.open_orders or ()
        self.cash = state.cash if _money(state.cash, zero=True) else None
        self.value: dict[str, Decimal] = {}  # held and open buys, at close and limit
        self.priced = True
        cut = _ZERO  # what the marks take off the last prices of stuck names
        for symbol, position in holdings.items():
            close = _fresh_close(state, symbol)
            mark = close
            if close is None and symbol in state.stuck:
                close, mark = state.stuck[symbol]
            if close is None or mark is None or not _count(position.quantity):
                self.priced = False
            elif position.quantity:
                self.value[symbol] = close * position.quantity
                cut += (close - mark) * position.quantity
        self.equity = (
            None
            if self.cash is None or not self.priced
            else self.cash + sum(self.value.values(), _ZERO) - cut
        )
        self.open_buys = [o for o in open_orders if o.side == "buy"]
        for order in self.open_buys:
            amount = order.limit_price * order.quantity
            self.value[order.symbol] = self.value.get(order.symbol, _ZERO) + amount
        self.traded = sum((o.limit_price * o.quantity for o in open_orders), _ZERO)
        for symbol, quantity in sells.items():
            quote = _fresh_close(state, symbol)
            self.traded += quantity * (quote or _ZERO)
        # names that will still be held if the sells fill and the open buys do too
        gone = {o.symbol: 0 for o in open_orders}
        for order in open_orders:
            if order.side == "sell":
                gone[order.symbol] += order.quantity
        self.names = {
            s
            for s, p in holdings.items()
            if _count(p.quantity) and p.quantity > gone.get(s, 0) + sells.get(s, 0)
        } | {o.symbol for o in self.open_buys}

    def planned(self, order: Order) -> bool:
        """Whether `order` only brings the holding up to what the build plan asks for."""
        build = self.state.build
        if build is None:
            return False
        position = (self.state.holdings or {}).get(order.symbol)
        held = position.quantity if position else 0
        target = build.targets.get(order.symbol, 0)
        return _count(target) and _count(held) and held + order.quantity <= target

    def instrument(self, symbol: str) -> Instrument | None:
        return (self.state.instruments or {}).get(symbol)

    def is_share(self, symbol: str) -> bool:
        """Anything not known to be an ETF counts as a share."""
        known = self.instrument(symbol)
        return symbol not in self.config.instruments.allowed_etfs and (
            known is None or known.kind != "etf"
        )

    def cost(self, symbol: str, quantity: int, price: Decimal) -> Decimal | None:
        """Price plus charges of a buy, or None if it cannot be priced."""
        known, costs = self.instrument(symbol), self.state.costs
        if known is None or costs is None:
            return None
        try:
            kind = "share" if known.kind == "share" else etf_instrument(symbol, costs)
            fees = charges(
                "buy",
                quantity,
                price,
                CHARGES_SEGMENT,
                self.state.trade_date,
                costs,
                instrument=kind,
                symbol=symbol,
            )
        except CostsError:
            return None
        return price * quantity + fees.total


def _variances(covariance: Covariance | None, session: date) -> dict[str, int] | None:
    """Symbol -> row, if the matrix is from `session` and is a covariance matrix: whole, finite,
    symmetric and positive semi-definite (else a variance could come out as zero)."""
    if covariance is None or covariance.session != session:
        return None
    size = len(covariance.symbols)
    if len(covariance.matrix) != size or any(len(row) != size for row in covariance.matrix):
        return None
    matrix = np.array(covariance.matrix, dtype=np.float64).reshape(size, size)
    if not np.isfinite(matrix).all() or not np.allclose(matrix, matrix.T, rtol=0, atol=PSD_ERROR):
        return None
    if size and float(np.linalg.eigvalsh(matrix)[0]) < -PSD_ERROR:
        return None
    return {symbol: i for i, symbol in enumerate(covariance.symbols)}


def _estimated(book: _Book, rows: Mapping[str, int], symbol: str) -> bool:
    covariance = book.state.covariance
    assert covariance is not None  # rows come from it
    row = rows.get(symbol)
    return row is not None and covariance.matrix[row][row] > 0


def _buy_reasons(
    order: Order, book: _Book, rows: Mapping[str, int] | None, halted: bool
) -> list[str]:
    """The rules for one buy, apart from the size limits."""
    state, config, symbol = book.state, book.config, order.symbol
    moving_out = order.origin == KILL_ORIGIN and symbol == book.safe
    if halted and not moving_out:
        return ["kill_switch_halted"]
    out = []
    known = book.instrument(symbol)
    listed_etf = symbol in config.instruments.allowed_etfs
    if known is None or known.kind not in ("share", "etf") or (listed_etf and known.kind != "etf"):
        out.append("unknown_instrument")
    elif known.kind == "etf" and not listed_etf:
        out.append("etf_not_allowed")
    if any(o.symbol == symbol for o in book.open_buys):
        out.append("open_order_exists")
    if state.pending_sessions != 0:
        out.append("pending_sessions")
    if state.mode not in ("paper", "live"):
        out.append("unknown_mode")
    if symbol != book.safe:
        out += _risk_buy_reasons(order, book, rows)
    if moving_out and halted:
        return out  # the move to the safe ETF: only cash and the capital ceiling size it
    if book.equity is None:
        out.append("unpriced_holding")
    if state.stressed:
        out.append("unpriced_book")
    if not _money(state.equity_peak):
        out.append("unknown_drawdown")
    if not _money(state.turnover_used, zero=True):
        out.append("turnover_unknown")
    return out


def _risk_buy_reasons(order: Order, book: _Book, rows: Mapping[str, int] | None) -> list[str]:
    """The rules for a buy of anything but the safe ETF."""
    state, symbol = book.state, order.symbol
    out = []
    position = (state.holdings or {}).get(symbol)
    # buying up to the build plan is not averaging down
    if position is not None and position.quantity and not book.planned(order):
        close = _fresh_close(state, symbol)
        cost = position.avg_cost
        if not _money(cost) or (
            close is not None and _money(order.limit_price) and min(order.limit_price, close) < cost  # type: ignore[operator]
        ):
            out.append("no_averaging_down")
    if book.is_share(symbol):
        flags = state.flags
        if (
            flags is None
            or flags.trade_date != state.trade_date
            or not flags.names >= BLOCKING_FLAGS
            or symbol not in flags.universe
        ):
            out.append("flags_unknown")
        elif symbol in flags.flagged:
            out.append("surveillance_flag")
    known = book.instrument(symbol)
    # an unlabelled share is allowed: `per_sector` counts it against every sector (fix 4). An ETF
    # has no sector, and is capped at its sleeve's share instead of the stock cap (fix 1)
    if known is not None and not book.is_share(symbol) and not _share_of_book(known.cap):
        out.append("no_sleeve_cap")
    atr = (state.atr or {}).get(symbol)
    if atr is None or not (math.isfinite(atr) and atr > 0):
        out.append("no_atr_for_disaster_stop")
    if rows is None:
        out.append("no_covariance")
    else:
        if not _estimated(book, rows, symbol):
            out.append("no_volatility_estimate")
        if not all(_estimated(book, rows, s) for s in book.value if s != book.safe):
            out.append("unestimated_holding")
    return out


class _Sizing:
    """Shrinks the buys that passed, in place, until every size limit holds."""

    def __init__(self, book: _Book, buys: Mapping[str, Order], halted: bool) -> None:
        self.book, self.buys, self.halted = book, buys, halted
        self.quantity = {s: o.quantity for s, o in buys.items()}
        self.reasons: dict[str, list[str]] = {s: [] for s in buys}

    def amount(self, symbol: str) -> Decimal:
        return self.buys[symbol].limit_price * self.quantity[symbol]

    def cut(self, symbol: str, quantity: int, reason: str) -> None:
        if quantity < self.quantity[symbol]:
            self.quantity[symbol] = quantity
            self.reasons[symbol].append(reason)

    def share_out(self, members: list[str], room: Decimal, reason: str) -> None:
        """Scale `members` pro rata so that their value is within `room`."""
        asked = sum((self.amount(s) for s in members), _ZERO)
        if asked <= max(room, _ZERO):
            return
        for symbol in members:
            self.cut(symbol, int(self.quantity[symbol] * max(room, _ZERO) // asked), reason)

    def per_name(self) -> None:
        book = self.book
        if book.equity is None:
            return
        stock = book.config.position.max_weight_per_stock
        for symbol, order in self.buys.items():
            if symbol == book.safe:
                continue
            most, reason = stock, "max_weight_per_stock"
            if not book.is_share(symbol):
                known = book.instrument(symbol)
                assert known is not None and known.cap is not None  # `_risk_buy_reasons`
                most, reason = known.cap, "max_sleeve_weight"
            room = max(most * book.equity - book.value.get(symbol, _ZERO), _ZERO)
            self.cut(symbol, int(room // order.limit_price), reason)

    def per_sector(self) -> None:
        book = self.book
        if book.equity is None:
            return
        most = book.config.position.max_sector_weight * book.equity

        def sector(symbol: str) -> str | None:
            known = book.instrument(symbol)
            return (known.sector or None) if known else None

        # The allowed ETFs are in no sector and count against none. Only the config says which they
        # are: a share mislabelled "etf" still counts in its sector.
        etfs = book.config.instruments.allowed_etfs
        held = {s: v for s, v in book.value.items() if s not in etfs}
        stocks = [s for s in self.buys if s not in etfs]
        unknown = [s for s in stocks if sector(s) is None]

        def used(*sectors: str | None) -> Decimal:
            return sum((v for s, v in held.items() if sector(s) in sectors), _ZERO)

        # A name with no sector could belong to any: it counts against every one, held or bought.
        held_or_bought = {sector(s) for s in [*held, *stocks]}
        for name in sorted(x for x in held_or_bought if x is not None):
            members = [*(s for s in stocks if sector(s) == name), *unknown]
            self.share_out(members, most - used(name, None), "max_sector_weight")
        self.share_out(unknown, most - used(None), "max_sector_weight")

    def whole_book(self) -> None:
        """Turnover, the halved exposure of the ladder, the live capital ceiling."""
        book, state, config = self.book, self.book.state, self.book.config
        everything = list(self.buys)
        if not everything:
            return
        if not self.halted and book.equity is not None:
            assert state.turnover_used is not None and state.equity_peak is not None
            limit = config.portfolio.max_daily_turnover_fraction * book.equity
            room = limit - state.turnover_used - book.traded
            waived = state.build is not None and state.build.waive_turnover
            limited = [s for s in everything if not (waived and book.planned(self.buys[s]))]
            self.share_out(limited, room, "max_daily_turnover")
            if rung_on(state, book.equity, config):
                risky = sum((v for s, v in book.value.items() if s != book.safe), _ZERO)
                members = [s for s in everything if s != book.safe]
                share = state.running_share if _share_of_book(state.running_share) else _ZERO
                room = book.equity * share / 2 - risky
                self.share_out(members, room, "drawdown_halve_exposure")
        if state.mode == "live":
            capital = config.capital
            ceiling = (
                capital.max_live_capital_inr
                if state.graduated
                else capital.initial_live_capital_inr
            )
            self.share_out(
                everything, ceiling - sum(book.value.values(), _ZERO), "max_live_capital"
            )

    def cash(self) -> None:
        """No leverage: price plus charges of every open and new buy within the cash held."""
        book = self.book
        spent = [book.cost(o.symbol, o.quantity, o.limit_price) for o in book.open_buys]
        for symbol, order in self.buys.items():
            if self.quantity[symbol] and book.cost(symbol, 1, order.limit_price) is None:
                self.cut(symbol, 0, "charges_unknown")
        if book.cash is None or None in spent:
            for symbol in self.buys:
                self.cut(symbol, 0, "no_leverage" if book.cash is None else "charges_unknown")
            return
        room = book.cash - sum((x for x in spent if x is not None), _ZERO)
        while live := [s for s, q in self.quantity.items() if q]:
            total = _ZERO
            for symbol in live:
                cost = book.cost(symbol, self.quantity[symbol], self.buys[symbol].limit_price)
                assert cost is not None  # one share of it was priced above
                total += cost
            if total <= room:
                return
            share = max(room, _ZERO) / total
            for symbol in live:
                scaled = int(self.quantity[symbol] * share)
                self.cut(symbol, min(scaled, self.quantity[symbol] - 1), "no_leverage")

    def volatility(self, rows: Mapping[str, int] | None) -> None:
        book = self.book
        risky = [s for s in self.buys if s != book.safe and self.quantity[s]]
        if not risky or book.equity is None:
            return
        covariance = book.state.covariance
        assert rows is not None and covariance is not None  # a risky buy passed `_buy_reasons`
        equity = float(book.equity)
        target = float(book.config.portfolio.target_annual_volatility)
        base = {s: float(v) / equity for s, v in book.value.items() if s != book.safe}

        def vol(share: float) -> float:
            weights = dict(base)
            for s in risky:
                weights[s] = weights.get(s, 0.0) + share * float(self.amount(s)) / equity
            total = sum(
                w * v * covariance.matrix[rows[a]][rows[b]]
                for a, w in weights.items()
                for b, v in weights.items()
            )
            return math.sqrt(max(total, 0.0))

        if vol(1.0) <= target:
            return
        low, high = 0.0, 1.0
        for _ in range(50):  # convex along the line, so the fitting shares are [0, low]
            middle = (low + high) / 2
            low, high = (middle, high) if vol(middle) <= target else (low, middle)
        for symbol in risky:
            self.cut(symbol, int(self.quantity[symbol] * low), "target_annual_volatility")
        if vol(1.0) > target:  # whole shares broke a hedge, or the book is over already
            for symbol in risky:
                self.cut(symbol, 0, "target_annual_volatility")

    def run(self, rows: Mapping[str, int] | None) -> None:
        self.per_name()
        self.per_sector()
        self.whole_book()
        self.cash()
        self.volatility(rows)


def _size(
    book: _Book, buys: Mapping[str, Order], rows: Mapping[str, int] | None, halted: bool
) -> _Sizing:
    """Size the buys; if the shares then held would be too few, drop the share buys and size the
    rest again."""
    sizing = _Sizing(book, buys, halted)
    sizing.run(rows)
    shares = {s for s in buys if book.is_share(s)}
    held = {s for s in book.names if book.is_share(s)} | {s for s in shares if sizing.quantity[s]}
    least = book.config.position.min_holdings_momentum_sleeve
    if book.state.build is not None:  # the names still to be bought count too
        targets = book.state.build.targets
        held |= {s for s, q in targets.items() if _count(q) and q and book.is_share(s)}
    # the minimum of names is suspended while the -15% rung holds the book down
    suspended = rung_on(book.state, book.equity, book.config)
    if suspended or len(held) >= least or not any(sizing.quantity[s] for s in shares):
        return sizing
    rest = _Sizing(book, {s: o for s, o in buys.items() if s not in shares}, halted)
    rest.run(rows)
    for symbol in shares:
        rest.quantity[symbol] = 0
        rest.reasons[symbol] = [*sizing.reasons[symbol], "min_holdings"]
    return rest


def _halted(book: _Book) -> bool:
    """Persisted halt, or a trigger or ladder rung the caller has not yet persisted."""
    state = book.state
    drawdown = None
    if book.equity is not None and _money(state.equity_peak):
        peak = max(state.equity_peak, book.equity)  # type: ignore[type-var]
        drawdown = 1 - book.equity / peak if peak else None
    seen = Observations(
        drawdown=drawdown,
        reconciled=state.reconciled,
        order_errors=state.order_errors,
        pending_sessions=state.pending_sessions,
    )
    return state.kill is None or state.kill.halted or bool(evaluate(seen, book.config))


def _sells(
    orders: Sequence[Order], state: GateState, config: RiskConfig, verdicts: list[Verdict | None]
) -> dict[str, int]:
    """Judge the sells into `verdicts`: within the band, never more than is held and not already
    on its way out. Returns the quantity approved per symbol."""
    assert state.holdings is not None and state.open_orders is not None  # `_global_reasons`
    sold: dict[str, int] = {}
    for index, order in enumerate(orders):
        if order.side != "sell":
            continue
        if reasons := _order_reasons(order, state, config):
            verdicts[index] = Verdict(order, 0, tuple(reasons))
            continue
        position = state.holdings.get(order.symbol)
        held = position.quantity if position and _count(position.quantity) else 0
        pending = sum(
            o.quantity for o in state.open_orders if o.side == "sell" and o.symbol == order.symbol
        )
        quantity = min(order.quantity, max(held - pending - sold.get(order.symbol, 0), 0))
        sold[order.symbol] = sold.get(order.symbol, 0) + quantity
        cut = () if quantity == order.quantity else ("no_short",)
        verdicts[index] = Verdict(order, quantity, cut)
    return sold


def check(orders: Sequence[Order], state: GateState) -> GateResult:
    """Sort `orders` into approved, trimmed and rejected, each with its reasons."""
    config = state.config
    verdicts: list[Verdict | None] = [None] * len(orders)

    def reject(index: int, reasons: Sequence[str]) -> None:
        verdicts[index] = Verdict(orders[index], 0, tuple(reasons))

    blocked = ["no_risk_config"] if config is None else _global_reasons(state, config)
    if blocked or config is None:
        for index in range(len(orders)):
            reject(index, blocked)
        return _sorted(verdicts)

    sold = _sells(orders, state, config, verdicts)
    book = _Book(state, config, sold)
    halted = _halted(book)
    rows = _variances(state.covariance, state.last_session)
    asked = [o.symbol for o in orders if o.side == "buy"]
    selling = {o.symbol for o in orders if o.side == "sell"}
    passed: dict[str, tuple[int, Order]] = {}
    for index, order in enumerate(orders):
        if order.side == "sell":
            continue
        reasons = _order_reasons(order, state, config)
        if order.side == "buy" and not reasons:
            if asked.count(order.symbol) > 1:
                reasons.append("duplicate_buy")
            if order.symbol in selling:
                reasons.append("buy_and_sell_same_symbol")
            reasons += _buy_reasons(order, book, rows, halted)
        if reasons:
            reject(index, reasons)
        else:
            passed[order.symbol] = (index, order)

    sizing = _size(book, {s: o for s, (_, o) in passed.items()}, rows, halted)
    for symbol, (index, order) in passed.items():
        verdicts[index] = Verdict(order, sizing.quantity[symbol], tuple(sizing.reasons[symbol]))
    return _sorted(verdicts)


def _sorted(verdicts: Sequence[Verdict | None]) -> GateResult:
    done = [v for v in verdicts if v is not None]
    return GateResult(
        tuple(v for v in done if v.quantity and v.quantity == v.order.quantity),
        tuple(v for v in done if v.quantity and v.quantity != v.order.quantity),
        tuple(v for v in done if not v.quantity),
    )
