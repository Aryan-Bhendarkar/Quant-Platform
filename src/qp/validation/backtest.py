"""PROTECTED. The point-in-time backtest every strategy goes through (P1-03).

It drives the live code: `Strategy.evaluate`, `qp.decision.portfolio.construct` (basket sleeve) or
`qp.decision.sleeve.switch_target` (one-ETF sleeve), the build plan (`qp.decision.plan`), the
pre-trade gate (`qp.risk.gate`) and `qp.decision.stops`. Per session, in order:

1. splits and bonuses rescale the held quantity, entry price and stop;
2. orders decided at the previous close fill at this open: sells, then tax due, then buys (never
   more than the cash held). A name with no price today loses its order, like an expired AMO;
3. disaster stops are checked on lots bought before today (market orders once triggered);
4. the book is marked at the close;
5. on a rebalance session the strategy is asked and its target quantities become the build plan,
   which is worked for up to five sessions. Every order passes the gate, as in paper.

With `ladder` (the default) a drawdown to -15% sells down to half the running share until a
rebalance finds it under 12%, a drawdown to the kill rung sells to the safe ETF, and the sleeve
restarts 21 sessions later with its peak reset. 35% below the lifetime high stops it for good:
nobody is there to sign the review. Validation judges the run without any of this.

Every fill pays `qp.validation.costs.charges()` and slippage, topped up to
`costs.conservative_total_per_side` of its value (spec section 15), plus the DP charge per ISIN
sold a day. Capital-gains tax is computed per financial year on the closed lots (first in, first
out) and paid at the start of the next one. The last session sells the book at its close.

Orders (the tax sales too) are limit orders within `orders.max_price_deviation_from_last_close` of
the previous close: filled at the open if it is inside the limit, else at the limit if the day's
range reaches it, else expired. Slippage is charged on top.

Not modelled: dividends (none are credited), tax on non-equity funds (reported by year, see
`untaxed_by_year`), interest on cash, and surveillance history: only the BE and BZ series are
barred, and buys made without the rest are counted in `notes`.
"""

from __future__ import annotations

import dataclasses
import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Protocol

import polars as pl
import yaml

from qp.coverage import Coverage, require_full
from qp.decision.limits import band_limit, limit_fill
from qp.decision.plan import (
    FIRST_BUILD,
    REBALANCE,
    RESTART,
    BuildPlan,
    limit_sells,
    rung_sells,
    waives_turnover,
)
from qp.decision.portfolio import (
    RISK_LIMITS_FILE,
    Holding,
    PortfolioConfig,
    construct,
    ewma_covariance,
)
from qp.decision.sleeve import switch_target
from qp.decision.stops import average_true_range, disaster_stop_price, stop_fill_price
from qp.features.compute import known_after
from qp.features.store import FeatureView
from qp.risk import config as risk_config
from qp.risk import gate
from qp.risk.killswitch import LIFETIME_DRAWDOWN, KillStatus
from qp.risk.marks import MERGED, UNKNOWN, Stuck, equity_price, stressed
from qp.strategies.base import SIGNAL_SCHEMA, load_strategy_config
from qp.strategies.index_trend_filter import IndexTrendFilter
from qp.strategies.nifty200_momentum import Nifty200Momentum
from qp.validation import costs
from qp.validation.guard import research_end
from qp.validation.holdout import holdout_start

SEGMENT = "NSE_EQ_DELIVERY"
VALIDATION_FILE = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"
# The cost table has no STT before this date (ADR 0019): nothing is priced earlier.
COSTS_FROM = date(2005, 9, 20)
STRESS_PERCENT = 0.5  # brokerage a side before STRESS_UNTIL (ticket P1-03, ADR 0019)
STRESS_UNTIL = date(2019, 10, 1)
GRANDFATHER_CLOSE = date(2018, 1, 31)
_GRANDFATHER_BOUGHT_BEFORE = date(2018, 2, 1)
_GRANDFATHER_SOLD_FROM = date(2018, 4, 1)
MAX_STALE = timedelta(days=10)
_WINDOW = 300  # sessions of prices handed to construct (its covariance uses 252)
_PAISA = Decimal("0.01")
_ZERO = Decimal("0")
_APRIL = 4  # the financial year starts on 1 April
_DUST = 1e-9  # weights below this are floating-point noise
_NO_TURNOVER_LIMIT = 10.0  # targets are whole; the plan and the gate spread the trading out
_TWO = 2  # the fewest points that make a curve

STRATEGIES: dict[str, Callable[[], Any]] = {
    "index_trend_filter": IndexTrendFilter,
    "nifty200_momentum": Nifty200Momentum,
}
_BASKETS = ("nifty200_momentum",)
# a month of the universe with fewer of its names labelled is not backtested (rules rewrite, fix 4)
MIN_LABELLED = 0.95
# A triggered stop goes to market, and the last session's book is marked out at its close.
_UNLIMITED = ("stop", "final")
_FORCED = ("kill", "rung")  # their sells may be limited 5% below the close
RESTART_SESSIONS = 21  # after a drawdown halt (rules rewrite, fix 3)
_BARRED_SERIES = ("BE", "BZ", "SZ")  # the surveillance bar that the price series itself shows
_DECIDED_AT = time(18, 0)  # IST, after the close is known


class HoldoutLeakError(Exception):
    """A row or date on or after `holdout.start` reached the backtest."""


class BacktestError(Exception):
    """The backtest cannot be run on what it was given."""


@dataclass(frozen=True)
class Bar:
    symbol: str
    open: float
    high: float
    low: float
    close: float
    adj_close: float
    adj_factor: float
    series: str = "EQ"


class SectorLookup(Protocol):
    """The sector of a ticker on a day (`qp.data.sectors.Sectors`)."""

    def of(self, symbol: str, day: date, *, security_id: str | None = None) -> str | None: ...


@dataclass(frozen=True)
class MarketData:
    """Everything a run may see. Build it with `market_data`, which checks the holdout."""

    prices: pl.DataFrame
    features: FeatureView
    sessions: list[date]
    universe: pl.DataFrame | None
    delisted: Callable[[date], frozenset[str]]
    bars: dict[str, dict[date, Bar]]
    days: dict[str, list[date]]
    keys: dict[tuple[str, date], str]
    sectors: SectorLookup | None = None
    ex_dates: frozenset[tuple[str, date]] = frozenset()  # (symbol, ex-date)
    merged: Callable[[date], frozenset[str]] = lambda _day: frozenset()  # keys known merged


def _refuse(last: object, what: str) -> None:
    if isinstance(last, date) and last >= research_end():
        raise HoldoutLeakError(
            f"{what} reach {last}, on or after holdout.start {holdout_start()} (CLAUDE.md rule 5)"
        )


def market_data(
    prices: pl.DataFrame,
    features: FeatureView,
    sessions: list[date],
    *,
    universe: pl.DataFrame | None = None,
    delisted: Callable[[date], frozenset[str]] | None = None,
    ex_dates: frozenset[tuple[str, date]] = frozenset(),
    merged: Callable[[date], frozenset[str]] | None = None,
    sectors: SectorLookup | None = None,
) -> MarketData:
    """`prices`: date, symbol, series, open, high, low, close, adj_close, adj_factor, turnover and
    optionally security_key (the company) and price_break. `sessions`: every day the market traded.
    `universe`: asof, as_of, symbol, coverage and optionally security_id. `delisted(day)`: the
    keys known on `day` to be delisted or merged.
    `ex_dates`: (key, ex-date) of every corporate action; no order trades that key that day
    (disaster stops still can). `merged(day)`: the keys known on `day` to be merged, which keep
    their last price when they stop trading.
    `sectors`: needed by a basket strategy.
    Raises `HoldoutLeakError` rather than filter."""
    _refuse(prices["date"].max(), "prices")
    _refuse(max(sessions, default=None), "sessions")
    _refuse(features.newest_date(), "features")
    if universe is not None:
        _refuse(universe["asof"].max(), "universe rows")
    funds = list(costs.CostsConfig.load().etf_instruments)
    company = pl.col("security_key") if "security_key" in prices.columns else pl.col("symbol")
    frame = (
        prices.with_columns(
            pl.when(pl.col("symbol").is_in(funds))
            .then(pl.col("symbol"))
            .otherwise(company)
            .alias("key"),
            (pl.col("series") == "EQ").alias("_eq"),
        )
        .sort("key", "date", "_eq", "turnover", descending=[False, False, True, True])
        .unique(["key", "date"], keep="first", maintain_order=True)
        .drop("_eq")
    )
    bars: dict[str, dict[date, Bar]] = {}
    keys: dict[tuple[str, date], str] = {}
    columns = ["key", "date", "symbol", "open", "high", "low", "close", "adj_close", "adj_factor"]
    columns.append("series")
    for key, day, symbol, *values in frame.select(columns).iter_rows():
        bars.setdefault(key, {})[day] = Bar(symbol, *values)
        keys[symbol, day] = key
    return MarketData(
        prices=frame,
        features=features,
        sessions=sorted(set(sessions)),
        universe=universe,
        delisted=delisted or (lambda _day: frozenset()),
        bars=bars,
        days={key: sorted(by_day) for key, by_day in bars.items()},
        keys=keys,
        sectors=sectors,
        ex_dates=ex_dates,
        merged=merged or (lambda _day: frozenset()),
    )


@dataclass(frozen=True)
class Fill:
    date: date
    symbol: str
    side: str
    qty: int
    price: Decimal  # slippage included
    charges: costs.Charges
    slippage: Decimal
    top_up: Decimal  # up to conservative_total_per_side
    reason: str

    @property
    def turnover(self) -> Decimal:
        return self.price * self.qty


@dataclass
class BacktestRun:
    strategy: str
    coverage: Coverage
    experiment: str
    capital: Decimal
    equity: list[tuple[date, float]] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    settlements: list[tuple[date, costs.SettlementCharges]] = field(default_factory=list)
    trades: list[costs.Trade] = field(default_factory=list)
    taxes: dict[str, costs.TaxResult] = field(default_factory=dict)
    tax_paid: Decimal = _ZERO
    untaxed_gain: Decimal = _ZERO  # realised in funds whose tax is not modelled
    untaxed_by_year: dict[str, Decimal] = field(default_factory=dict)  # the same, by financial year
    written_off: Decimal = _ZERO  # held names with no price left, counted as worth nothing
    min_cash: Decimal = _ZERO
    notes: Counter[str] = field(default_factory=Counter)


@dataclass
class _Lot:
    qty: int
    price: Decimal
    day: date


@dataclass
class _Position:
    symbol: str
    lots: list[_Lot]
    factor: float  # adj_factor of the price basis the lots are in
    close: float
    seen: date
    stop: float | None = None
    missed: int = 0  # sessions in a row with no bar

    @property
    def qty(self) -> int:
        return sum(lot.qty for lot in self.lots)

    @property
    def value(self) -> Decimal:
        return _money(self.close) * self.qty


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 4)))


def _paisa(value: Decimal) -> Decimal:
    return value.quantize(_PAISA, rounding=ROUND_HALF_UP)


def _fy(day: date) -> str:
    first = day.year if day.month >= _APRIL else day.year - 1
    return f"{first}-{str(first + 1)[-2:]}"


def stressed_costs(config: costs.CostsConfig) -> costs.CostsConfig:
    """`config` with 0.50% brokerage a side before 2019-10-01 (ADR 0019's rejected high case)."""
    stress = {
        "effective_from": date(2005, 1, 1),
        "model": "percent_capped",
        "percent_of_turnover": STRESS_PERCENT,
        "cap_per_order_inr": 10**12,
        "min_per_order_inr": 5,
        "verification": "assumed",
    }
    segments = {}
    for name, tables in config.segments.items():
        later = [
            b
            for b in tables["brokerage"]
            if date.fromisoformat(str(b["effective_from"])) >= STRESS_UNTIL
        ]
        segments[name] = {**tables, "brokerage": [stress, *later]}
    return dataclasses.replace(config, segments=segments)


def cost_rates() -> tuple[Decimal, Decimal]:
    """(slippage, minimum total) per side, from `config/validation.yaml`."""
    raw = yaml.safe_load(VALIDATION_FILE.read_text(encoding="utf-8"))["costs"]
    return Decimal(str(raw["slippage_per_side"])), Decimal(str(raw["conservative_total_per_side"]))


class _Book:
    """Cash, lots and the ledger of one run."""

    def __init__(self, run: BacktestRun, data: MarketData, config: costs.CostsConfig) -> None:
        self.run, self.data, self.config = run, data, config
        self.cash = run.capital
        self.held: dict[str, _Position] = {}
        self.liability = _ZERO
        self.slip, self.floor = cost_rates()
        self._sold_today: set[str] = set()
        self.stuck: dict[str, tuple[Decimal, Decimal]] = {}  # (last price, marked price)
        self.stressed = False
        self._day: date | None = None
        limits = yaml.safe_load(RISK_LIMITS_FILE.read_text(encoding="utf-8"))
        self.band = float(limits["orders"]["max_price_deviation_from_last_close"])
        stop = limits["disaster_stop"]
        self.stops_on = bool(stop["enabled"])
        self.atr_days = int(stop["atr_days"])
        self.stop_rule = {
            "atr_multiple": float(stop["atr_multiple"]),
            "min_distance": float(stop["min_distance"]),
            "max_distance": float(stop["max_distance"]),
        }

    def start_day(self, day: date) -> None:
        self._day, self._sold_today = day, set()
        for key, position in self.held.items():
            bar = self.data.bars[key].get(day)
            if bar is None:
                continue
            position.symbol = bar.symbol
            ratio = bar.adj_factor / position.factor
            if not math.isclose(ratio, 1.0, rel_tol=1e-9):
                self._split(position, ratio, bar)

    def _split(self, position: _Position, ratio: float, bar: Bar) -> None:
        exact = Decimal(str(round(ratio, 10)))
        for lot in position.lots:
            shares = lot.qty * exact
            lot.qty = int(shares)
            self.cash += _paisa((shares - lot.qty) * _money(bar.open))  # fraction, paid in cash
            lot.price /= exact
        position.lots = [lot for lot in position.lots if lot.qty > 0]
        position.factor = bar.adj_factor
        position.close = position.close / ratio
        if position.stop is not None:
            position.stop /= ratio

    def _cost(  # noqa: PLR0917 (one order's facts)
        self, side: costs.Side, symbol: str, qty: int, price: Decimal, raw: Decimal, day: date
    ) -> tuple[costs.Charges, Decimal, Decimal]:
        kind: costs.Instrument = (
            costs.etf_instrument(symbol, self.config)
            if symbol in self.config.etf_instruments
            else "share"
        )
        charged = costs.charges(
            side, qty, price, SEGMENT, day, self.config, instrument=kind, symbol=symbol
        )
        if charged.total <= 0:
            raise BacktestError(f"{symbol} on {day}: a fill without charges")
        slippage = _paisa(abs(price - raw) * qty)
        top_up = max(_ZERO, _paisa(self.floor * price * qty - charged.total - slippage))
        return charged, slippage, top_up

    def _limit_fill(
        self, key: str, day: date, level: float, *, buying: bool, band: float | None = None
    ) -> float | None:
        """Where a limit order placed on the previous close fills on `day`, or None if it
        expires. `level` is the price the order would get unlimited (the open)."""
        days = self.data.days[key]
        found = bisect_left(days, day)
        if not found:
            return None  # no last close to set a limit from
        last, bar = self.data.bars[key][days[found - 1]], self.data.bars[key][day]
        close = last.close * last.adj_factor / bar.adj_factor  # in today's price basis
        band = self.band if band is None else band
        limit = close * (1 + band if buying else 1 - band)
        price = limit_fill(level, bar.low, bar.high, limit, buying=buying)  # paper's rule too
        if price is None:
            self.run.notes["order_expired_limit"] += 1
        return price

    def buy(self, key: str, qty: int, day: date, reason: str) -> None:
        bar = self.data.bars[key].get(day)
        if bar is None or bar.open <= 0:
            self.run.notes["order_expired_no_price"] += 1
            return
        level = self._limit_fill(key, day, bar.open, buying=True)
        if level is None:
            return
        raw = _money(level)
        price = _money(level * (1 + float(self.slip)))
        qty = min(qty, int(self.cash / (price * (1 + self.floor))))
        while qty > 0:
            charged, slippage, top_up = self._cost("buy", bar.symbol, qty, price, raw, day)
            total = price * qty + charged.total + top_up
            if total <= self.cash:
                break
            qty -= 1
        if qty <= 0:
            return
        self.cash -= total
        self.run.fills.append(
            Fill(day, bar.symbol, "buy", qty, price, charged, slippage, top_up, reason)
        )
        position = self.held.get(key)
        if position is None:
            position = self.held[key] = _Position(bar.symbol, [], bar.adj_factor, bar.close, day)
        position.lots.append(_Lot(qty, price, day))

    def sell(
        self, key: str, qty: int, day: date, level: float, reason: str, *, bar: Bar | None = None
    ) -> None:
        """Sell up to `qty` of the lots bought before `day`, at `level` less slippage."""
        position = self.held[key]
        bar = bar or self.data.bars[key][day]
        qty = min(qty, sum(lot.qty for lot in position.lots if lot.day < day))
        if qty <= 0:
            return
        if reason not in _UNLIMITED:
            band = float(gate.FORCED_BAND) if reason in _FORCED else None
            limited = self._limit_fill(key, day, level, buying=False, band=band)
            if limited is None:
                return
            level = limited
        raw = _money(level)
        price = _money(level * (1 - float(self.slip)))
        charged, slippage, top_up = self._cost("sell", bar.symbol, qty, price, raw, day)
        self.cash += price * qty - charged.total - top_up
        self.run.fills.append(
            Fill(day, bar.symbol, "sell", qty, price, charged, slippage, top_up, reason)
        )
        if key not in self._sold_today:
            self._sold_today.add(key)
            settled = costs.settlement_charges(1, day, config=self.config)
            self.run.settlements.append((day, settled))
            self.cash -= settled.total
        left = qty
        while left:
            lot = position.lots[0]
            used = min(lot.qty, left)
            self._close(key, bar, lot, used, price, day)
            lot.qty -= used
            left -= used
            if lot.qty == 0:
                position.lots.pop(0)
        if not position.lots:
            del self.held[key]

    def _close(  # noqa: PLR0917 (one sale's facts)
        self, key: str, bar: Bar, lot: _Lot, qty: int, price: Decimal, day: date
    ) -> None:
        instrument: costs.Instrument = "share"
        if bar.symbol in self.config.etf_instruments:
            instrument = costs.etf_instrument(bar.symbol, self.config)
        if instrument == "other_fund_unit":
            gain = (price - lot.price) * qty
            self.run.untaxed_gain += gain
            year = _fy(day)
            self.run.untaxed_by_year[year] = self.run.untaxed_by_year.get(year, _ZERO) + gain
            return
        close_2018 = None
        if lot.day < _GRANDFATHER_BOUGHT_BEFORE and day >= _GRANDFATHER_SOLD_FROM:
            days = self.data.days[key]
            found = bisect_right(days, GRANDFATHER_CLOSE)
            if found:
                then = self.data.bars[key][days[found - 1]]
                close_2018 = _money(then.adj_close / bar.adj_factor)
        self.run.trades.append(
            costs.Trade(bar.symbol, lot.day, day, qty, lot.price, price, instrument, close_2018)
        )

    def assess_tax(self, fy: str) -> None:
        """Add the tax on the sales of financial year `fy` to what is owed."""
        sales = [t for t in self.run.trades if _fy(t.sell_date) == fy]
        for name, result in costs.tax(sales, self.config).items():
            self.run.taxes[name] = result
            self.liability += result.total_tax_with_cess

    def pay_tax(self, day: date) -> set[str]:
        """Pay what is owed, selling a slice of everything if the cash does not cover it.
        Returns the keys sold."""
        sold: set[str] = set()
        if self.liability <= 0:
            return sold
        short = self.liability - self.cash
        if short > 0:
            open_value = {
                key: _money(bar.open) * position.qty
                for key, position in self.held.items()
                if (bar := self.data.bars[key].get(day)) is not None
                and (key, day) not in self.data.ex_dates  # the rest stays owed
            }
            total = sum(open_value.values(), _ZERO)
            if total > 0:
                share = min(Decimal(1), short * Decimal("1.02") / total)
                for key in sorted(open_value):
                    qty = math.ceil(self.held[key].qty * share)
                    self.sell(key, qty, day, self.data.bars[key][day].open, "tax")
                    sold.add(key)
        paid = min(self.liability, max(self.cash, _ZERO))
        self.cash -= paid
        self.liability -= paid
        self.run.tax_paid += paid
        return sold

    def check_stops(self, day: date) -> list[str]:
        """Sell what hit its disaster stop; returns those keys."""
        fired = []
        for key in sorted(self.held):
            position, bar = self.held[key], self.data.bars[key].get(day)
            if bar is None or position.stop is None:
                continue
            try:
                level = stop_fill_price(bar.open, bar.low, position.stop)
            except ValueError:
                self.run.notes["bad_bar_stop_unchecked"] += 1
                continue
            if level is not None:
                self.sell(key, position.qty, day, level, "stop")
                fired.append(key)
        return fired

    def mark(self, day: date) -> None:
        for key, position in list(self.held.items()):
            bar = self.data.bars[key].get(day)
            if bar is not None:
                position.close, position.seen, position.missed = bar.close, day, 0
                if self.stops_on and any(lot.day == day for lot in position.lots):
                    self._set_stop(key, position, bar, day)
            else:
                position.missed += 1
                gone = self.data.delisted(day) - self.data.merged(day)
                if day - position.seen > MAX_STALE and key in gone:
                    self.write_off(key)
        self._mark_stuck(day)

    def _mark_stuck(self, day: date) -> None:
        """Price the holdings with no bar today (rules rewrite, fix 11)."""
        merged = self.data.merged(day)
        stuck = {
            key: Stuck(p.qty, _money(p.close), MERGED if key in merged else UNKNOWN, p.missed)
            for key, p in self.held.items()
            if p.missed
        }
        full = self.cash - self.liability + sum((p.value for p in self.held.values()), _ZERO)
        self.stressed = stressed(stuck, equity=full)
        self.stuck = {key: (v.last, equity_price(v, bad=self.stressed)) for key, v in stuck.items()}

    def atr(self, key: str, day: date) -> float | None:
        """Average true range up to `day`, in that day's price basis; None if it has none."""
        days = self.data.days[key]
        end = bisect_right(days, day)
        used = days[max(0, end - self.atr_days - 1) : end]
        window = [self.data.bars[key][d] for d in used]
        frame = pl.DataFrame(
            {
                "date": used,
                "high": [b.high * b.adj_factor for b in window],
                "low": [b.low * b.adj_factor for b in window],
                "close": [b.close * b.adj_factor for b in window],
            }
        )
        try:
            atr = average_true_range(frame, self.atr_days)
        except ValueError:
            return None
        return None if atr is None else atr / window[-1].adj_factor

    def _set_stop(self, key: str, position: _Position, bar: Bar, day: date) -> None:
        atr = self.atr(key, day)
        if atr is None:
            self.run.notes["no_stop_no_atr"] += 1
            position.stop = None
            return
        entry = float(sum(lot.price * lot.qty for lot in position.lots) / position.qty)
        position.stop = disaster_stop_price(entry, atr, **self.stop_rule)

    def write_off(self, key: str) -> None:
        self.run.written_off += self.held.pop(key).value
        self.run.notes["written_off_no_price"] += 1

    def equity(self) -> Decimal:
        held = sum((p.value for p in self.held.values()), _ZERO)
        held -= sum(
            (
                (full - mark) * self.held[k].qty
                for k, (full, mark) in self.stuck.items()
                if k in self.held
            ),
            _ZERO,
        )
        return self.cash + held - self.liability

    def liquidate(self, day: date) -> None:
        for key, p in self.held.items():  # a name first missing today is marked like any other
            if day not in self.data.bars[key]:
                p.missed += 1
        for key in sorted(self.held):
            position = self.held[key]
            if day in self.data.bars[key]:
                self.sell(key, position.qty, day, self.data.bars[key][day].close, "final")
            elif day - position.seen > MAX_STALE:
                if key in self.data.merged(day):  # a merger pays: sold at the last price
                    last = position.close
                    bar = Bar(position.symbol, last, last, last, last, last, position.factor)
                    self.sell(key, position.qty, day, last, "final", bar=bar)
                else:
                    self.write_off(key)
        self._mark_stuck(day)
        self.assess_tax(_fy(day))
        paid = min(self.liability, max(self.cash, _ZERO))
        self.cash -= paid
        self.liability -= paid
        self.run.tax_paid += paid


Order = tuple[str, int, str]  # (key, signed quantity, reason)


def with_stuck(
    names: list[str], matrix: list[list[float]], stuck: Mapping[str, float]
) -> tuple[list[str], list[list[float]]]:
    """`matrix` with each name in `stuck` (key to variance) moving exactly as the equal-weighted
    portfolio of the others does, at its own volatility. That is a real return series, so the
    result stays a covariance matrix; giving it correlation 1 with every name would not."""
    live = [i for i, k in enumerate(names) if k not in stuck]
    real = [[matrix[i][j] for j in live] for i in live]
    with_all = [sum(row) / len(live) for row in real]  # each name against the portfolio
    spread = math.sqrt(max(sum(with_all) / len(live), 0.0)) if live else 0.0
    loading = [c / spread if spread > 0 else 0.0 for c in with_all]
    scale = [math.sqrt(v) for v in stuck.values()]
    rows = [[*row, *(sd * load for sd in scale)] for row, load in zip(real, loading, strict=True)]
    rows += [[*(sd * load for load in loading), *(sd * other for other in scale)] for sd in scale]
    return [*(names[i] for i in live), *stuck], rows


class _Decider:
    """Asks the strategy, keeps the build plan and turns it into gated orders for the next open."""

    def __init__(self, strategy: Any, data: MarketData, book: _Book, *, ladder: bool) -> None:
        self.strategy, self.data, self.book = strategy, data, book
        self.ladder = ladder
        self.limits = risk_config.parse(RISK_LIMITS_FILE.read_text(encoding="utf-8"))
        self.plan: BuildPlan | None = None
        self.peak = book.run.capital  # the highest equity at a close since the last restart
        self.highest = book.run.capital  # the lifetime reference: no restart resets it
        self.halted_at: int | None = None
        self.stopped_for_good = False
        self.rung = ""  # the -15% rung: "", "selling" or "active"
        self.restart = False
        self.basket = strategy.name in _BASKETS
        self.config = PortfolioConfig.load()
        self.share = capital_share(strategy.name)
        self.signals: pl.DataFrame | None = None  # still being worked
        self.has_viewed = False
        self.today = date.min  # the session being decided
        self.variance: dict[str, float] = {}  # each key's last estimate, for when it goes stuck

    def due(self, day: date, following: date) -> bool:
        if self.strategy.rebalance == "weekly":
            return day.isocalendar()[:2] != following.isocalendar()[:2]
        if self.strategy.rebalance == "monthly":
            return (day.year, day.month) != (following.year, following.month)
        raise BacktestError(f"unknown rebalance {self.strategy.rebalance!r}")

    def _universe(self, day: date) -> list[str]:
        if not self.basket:
            return list(self.strategy.symbols)
        table = self.data.universe
        assert table is not None  # checked before the run
        known = table.filter(pl.col("as_of") <= day)
        if known.is_empty():
            return []  # before the first table: the strategy has no view
        rows = known.filter(pl.col("asof") == known["asof"].max())
        names = []
        for row in rows.iter_rows(named=True):
            bar = self.data.bars.get(row.get("security_id") or row["symbol"], {}).get(day)
            names.append(bar.symbol if bar else str(row["symbol"]))
        return names

    def stopped(self, keys: list[str]) -> None:
        """Names a disaster stop sold are not bought back before the next rebalance."""
        if keys:
            self.signals = None
            if self.plan is not None:
                self.plan = self.plan.without(*keys)

    def split(self, day: date) -> None:
        """Rescale planned quantities for a split or bonus on `day`, held yet or not."""
        if self.plan is None:
            return
        for key in self.plan.targets:
            days = self.data.days.get(key, [])
            found = bisect_left(days, day)
            if not found or day not in self.data.bars[key]:
                continue
            before = self.data.bars[key][days[found - 1]].adj_factor
            ratio = self.data.bars[key][day].adj_factor / before
            if not math.isclose(ratio, 1.0, rel_tol=1e-9):
                self.plan = self.plan.split(key, Decimal(str(round(ratio, 10))))

    def orders(self, day: date, following: date, index: int) -> list[Order]:
        """Decided on the close of `day` for the open of `following`."""
        self.today = day
        equity = self.book.equity()
        restarted = self._halting(equity, index)
        if self.halted_at is not None:
            return self._kill_orders(day, following)
        if restarted or self.due(day, following):
            result = self.strategy.evaluate(
                known_after(day), self._universe(day), self.data.features
            )
            if result.no_view is not None:
                self.book.run.notes[f"no_view:{result.no_view.reason}"] += 1
            else:
                self.has_viewed = True
            self.signals = result.signals
            if self.signals is not None:
                self.plan = None  # a new rebalance replaces the plan
            calm = not self.book.stressed  # last prices under stress lift nothing
            below = 1 - equity / self.peak < gate.RUNG_LIFT
            if self.signals is not None and self.rung and calm and below:
                self.rung = ""
        if self.ladder and not self.rung and self._halves(equity):
            self.rung, self.plan = "selling", None
            self.book.run.notes["rung_sell_down"] += 1
        if self.signals is not None and equity > 0:
            self._make_plan(day, following, float(equity))
        if self.rung == "selling":
            held = {k: p.qty for k, p in self.book.held.items() if p.qty > 0}
            priced = all(
                day in self.data.bars[k] for k in held if k != self.limits.kill_switch.safe_etf
            )
            if sells := self._rung_sells():
                if self.plan:
                    self.plan = self.plan.worked()  # a plan ages every session, as in paper
                return self._gated(sells, day, following, build=None, reason="rung")
            if priced:
                self.rung = "active"
        return self._work(day, following)

    def _halting(self, equity: Decimal, index: int) -> bool:
        """Raise or lift the simulated halt. True on the session it restarts."""
        if not self.book.stressed:  # as paper: marks that are not trusted set no peak
            self.peak = max(self.peak, equity)
            self.highest = max(self.highest, equity)
        lifetime = self.ladder and equity <= (1 - LIFETIME_DRAWDOWN) * self.highest
        if lifetime and not self.stopped_for_good:
            self.stopped_for_good = True
            self.book.run.notes["lifetime_halt"] += 1
        if self.halted_at is not None:
            early = index - self.halted_at < RESTART_SESSIONS
            # marks that are not trusted restart nothing: the peak would reset to them
            if self.stopped_for_good or early or self.book.stressed:
                return False
            self.halted_at, self.peak, self.restart, self.rung = None, equity, True, ""
            self.book.run.notes["restart"] += 1
            return True
        if self.ladder and (lifetime or (self.peak > 0 and self._tripped(equity))):
            self.halted_at, self.plan, self.signals = index, None, None
            self.book.run.notes["kill_switch_halt"] += 1
        return False

    def _halves(self, equity: Decimal) -> bool:
        return self.peak > 0 and 1 - equity / self.peak >= self.limits.drawdown_ladder[1].drawdown

    def _rung_sells(self) -> list[tuple[str, int]]:
        held = {k: p.qty for k, p in self.book.held.items()}
        day = self.today
        prices = {k: bar.close for k in held if (bar := self.data.bars[k].get(day))}
        cap, safe = self.share / 2, self.limits.kill_switch.safe_etf
        stuck = self.book.stuck.items()
        full = sum(float(v[0]) * held[k] for k, v in stuck if k in held and k != safe)
        room = max(cap * float(self.book.equity()) - full, 0.0)  # stuck names count in full
        sells = rung_sells(
            {k: q for k, q in held.items() if k in prices},
            prices,
            equity=room / cap if cap > 0 else 0.0,
            cap=cap,
            safe=safe,
        )
        return [(k, -q) for k, q in sells.items()]

    def _tripped(self, equity: Decimal) -> bool:
        return 1 - equity / self.peak >= self.limits.drawdown_ladder[-1].drawdown

    def _make_plan(self, day: date, following: date, equity: float) -> None:
        current = {k: float(p.value) / equity for k, p in self.book.held.items()}
        target = self._target(day, following, current)
        if target is None:  # try again next session
            return
        self.signals = None
        held = {k: p.qty for k, p in self.book.held.items()}
        wanted: dict[str, int] = {}
        for key in sorted(set(target) | set(current)):
            weight, now = target.get(key, 0.0), current.get(key, 0.0)
            bar = self.data.bars[key].get(day)
            if weight <= _DUST:
                wanted[key] = 0
            elif abs(weight - now) <= _DUST:
                wanted[key] = held.get(key, 0)
            elif bar is not None:
                change = int((weight - now) * equity / bar.close)
                wanted[key] = max(held.get(key, 0) + change, 0)
        if self.restart:
            kind, self.restart = RESTART, False
        else:
            kind = REBALANCE if self.book.run.fills else FIRST_BUILD
        self.plan = BuildPlan(wanted, kind)

    def _work(self, day: date, following: date) -> list[Order]:
        """This session's orders towards the plan."""
        plan = self.plan
        if plan is None:
            return []
        held = {k: p.qty for k, p in self.book.held.items()}
        orders = plan.orders(held)
        if not orders or plan.expired:
            if orders:
                self.book.run.notes["plan_lapsed"] += 1
            self.plan = None
            return []
        waive = waives_turnover(
            plan.kind,
            plan.targets,
            held,
            etfs=self.limits.instruments.allowed_etfs,
            min_names=self.limits.position.min_holdings_momentum_sleeve,
        )
        if not waive:
            orders = limit_sells(
                orders,
                {k: bar.close for k, _ in orders if (bar := self.data.bars[k].get(day))},
                equity=float(self.book.equity()),
                limit=float(self.limits.portfolio.max_daily_turnover_fraction),
            )
        self.plan = plan.worked()
        orders = [(k, q) for k, q in orders if day in self.data.bars[k]]
        build = (plan.targets, waive)
        return self._gated(orders, day, following, build=build, reason="rebalance")

    def _kill_orders(self, day: date, following: date) -> list[Order]:
        """What a halt sends each evening until the book is out: every risky holding sold, and
        the cash held into the safe ETF."""
        safe = self.limits.kill_switch.safe_etf
        orders = [
            (k, -p.qty)
            for k, p in sorted(self.book.held.items())
            if k != safe and day in self.data.bars[k]
        ]
        bar = self.data.bars.get(safe, {}).get(day)
        if bar is not None:
            limit = self._limit(bar.close, "buy")
            qty = int(
                max(self.book.cash - self.book.liability, _ZERO) / (limit * (1 + self.book.floor))
            )
            if qty > 0:
                orders.append((safe, qty))
        return self._gated(orders, day, following, build=None, reason="kill")

    def _limit(self, close: float, side: str, *, forced: bool = False) -> Decimal:
        band = (
            gate.FORCED_BAND if forced else self.limits.orders.max_price_deviation_from_last_close
        )
        return band_limit(_money(close), band, buying=side == "buy")

    def _covariance(self, keys: list[str], day: date) -> gate.Covariance | None:
        sessions = self.data.sessions
        first = sessions[max(0, bisect_right(sessions, day) - _WINDOW)]
        prices = self.data.prices.filter(
            pl.col("key").is_in(keys), pl.col("date").is_between(first, day)
        ).select(pl.col("key").alias("symbol"), "date", "adj_close")
        unpriced = frozenset(k for k in keys if day not in self.data.bars[k])
        try:
            names, matrix = ewma_covariance(
                prices, keys, known_after(day), self.config, unpriced=unpriced
            )
        except ValueError:
            self.book.run.notes["no_covariance"] += 1
            return None
        rows = [[float(v) for v in row] for row in matrix]
        self.variance.update(
            {k: rows[i][i] for i, k in enumerate(names) if k not in self.book.stuck}
        )
        # a stuck holding keeps its last volatility: its missing days would otherwise take the
        # others' returns and shrink the estimate away
        held = {k: self.variance[k] for k in keys if k in self.book.stuck and k in self.variance}
        names, rows = with_stuck(list(names), rows, held)
        symbols = tuple(self._symbol(k, day) for k in names)
        return gate.Covariance(day, symbols, tuple(tuple(row) for row in rows))

    def _symbol(self, key: str, day: date) -> str:
        bar = self.data.bars[key].get(day)
        return bar.symbol if bar else self.book.held[key].symbol

    def _gated(
        self,
        orders: list[tuple[str, int]],
        day: date,
        following: date,
        *,
        build: tuple[Mapping[str, int], bool] | None,
        reason: str,
    ) -> list[Order]:
        """`orders` as the gate lets them through."""
        ex = self.data.ex_dates
        barred = [o for o in orders if (o[0], following) in ex]
        self.book.run.notes["skipped_ex_date"] += len(barred)
        orders = [o for o in orders if o not in barred]
        if not orders:
            return []
        book, safe = self.book, self.limits.kill_switch.safe_etf
        etfs = self.limits.instruments.allowed_etfs
        keys = sorted({k for k, _ in orders} | set(book.held))
        symbols = {k: self._symbol(k, day) for k in keys}
        if build is not None:
            symbols |= {
                k: self._symbol(k, day)
                for k, q in build[0].items()
                if q and (day in self.data.bars[k] or k in book.held)
            }
        sectors = self._sectors(sorted(symbols), day) if self.basket else {}
        quotes, instruments, holdings = {}, {}, {}
        for key, symbol in symbols.items():
            bar = self.data.bars[key].get(day)
            position = book.held.get(key)
            if bar is None:  # held, no price today: the gate is told it is stuck
                book.run.notes["held_unpriced"] += 1
            if bar is not None:
                quotes[symbol] = gate.Quote(_money(bar.close), day)
            if symbol in etfs:
                cap = None if symbol == safe else Decimal(str(self.share))
                instruments[symbol] = gate.Instrument("etf", None, cap)
            else:
                instruments[symbol] = gate.Instrument("share", sectors.get(key))
            if position is not None:
                cost = sum((lot.price * lot.qty for lot in position.lots), _ZERO) / position.qty
                holdings[symbol] = gate.Position(position.qty, cost)
        origins = {"kill": gate.KILL_ORIGIN, "rung": gate.FORCED_ORIGIN}
        batch = [
            gate.Order(
                symbols[k],
                "buy" if q > 0 else "sell",
                abs(q),
                self._limit(
                    float(quotes[symbols[k]].close),
                    "buy" if q > 0 else "sell",
                    forced=q < 0 and reason in _FORCED,
                ),
                origin=origins.get(reason, "strategy"),
            )
            for k, q in orders
        ]
        buys = [k for k, q in orders if q > 0 and symbols[k] != safe]
        shares = frozenset(symbols[k] for k in buys if symbols[k] not in etfs)
        flagged = frozenset(
            symbols[k]
            for k in buys
            if symbols[k] in shares and self.data.bars[k][day].series in _BARRED_SERIES
        )
        cash = max(book.cash - book.liability, _ZERO)
        stuck = {symbols[k]: v for k, v in book.stuck.items() if k in symbols}
        worth = cash + sum(
            (
                (stuck[s][1] if s in stuck else quotes[s].close) * p.quantity
                for s, p in holdings.items()
            ),
            _ZERO,
        )
        halted = reason == "kill"
        state = gate.GateState(
            config=self.limits,
            now=datetime.combine(day, _DECIDED_AT, gate.IST),
            trade_date=following,
            last_session=day,
            holdings_session=day,
            pending_sessions=0,
            unchecked_sessions=0,  # history is stored from official files
            mode="paper",
            graduated=False,
            kill=KillStatus(halted, "drawdown_ladder" if halted else ""),
            reconciled=True,
            order_errors=0,
            cash=cash,
            # without the ladder the peak is today's equity: the gate has no off switch
            equity_peak=max(self.peak, worth) if self.ladder else max(worth, _PAISA),
            holdings=holdings,
            open_orders=(),
            turnover_used=_ZERO,
            quotes=quotes,
            instruments=instruments,
            flags=gate.FlagCheck(following, gate.BLOCKING_FLAGS, shares, flagged),
            atr={symbols[k]: atr for k in buys if (atr := book.atr(k, day)) is not None},
            covariance=self._covariance(
                sorted({*buys, *(k for k in book.held if symbols[k] != safe)}), day
            )
            if buys
            else None,
            costs=book.config,
            running_share=Decimal(str(self.share)),
            rung_active=self.ladder and bool(self.rung),
            stuck=stuck,
            stressed=book.stressed,
            build=None
            if build is None
            else gate.Build({symbols[k]: q for k, q in build[0].items() if k in symbols}, build[1]),
        )
        result = gate.check(batch, state)
        keys_of = {s: k for k, s in symbols.items()}
        out = []
        for verdict in (*result.approved, *result.trimmed, *result.rejected):
            for why in verdict.reasons:
                book.run.notes[f"gate:{why}"] += 1
            if not verdict.quantity:
                continue
            symbol, side = verdict.order.symbol, verdict.order.side
            if side == "buy" and symbol in shares:
                book.run.notes["buy_without_surveillance_history"] += 1
            signed = verdict.quantity if side == "buy" else -verdict.quantity
            out.append((keys_of[symbol], signed, reason))
        return sorted(out, key=lambda order: (order[1] > 0, order[0]))

    def _target(
        self, day: date, following: date, current: Mapping[str, float]
    ) -> Mapping[str, float] | None:
        """Target weights by key; None if they cannot be worked out today."""
        assert self.signals is not None
        if not self.basket:
            chosen = self.signals.filter(pl.col("score") == 1.0)["symbol"].to_list()
            if not chosen:  # no view: keep what is held
                return dict(current)
            budget = self._etf_budget(chosen[0], day)
            if budget is None:  # no volatility estimate: keep what is held
                return None
            return switch_target(
                current,
                chosen[0],
                max_turnover=_NO_TURNOVER_LIMIT,
                budget=budget,
                min_resize=self.config.min_resize_weight,
            )
        return self._basket_target(day, following, current)

    def _etf_budget(self, chosen: str, day: date) -> float | None:
        """The sleeve's weight in `chosen`: its capital share, less if `chosen` alone would put
        the portfolio over the volatility target (fix 5). The safe ETF is not sized down."""
        if chosen == self.config.safe_etf:
            return self.share
        sessions = self.data.sessions
        first = sessions[max(0, bisect_right(sessions, day) - _WINDOW)]
        prices = self.data.prices.filter(
            pl.col("key") == chosen, pl.col("date").is_between(first, day)
        ).select(pl.col("key").alias("symbol"), "date", "adj_close")
        names, cov = ewma_covariance(prices, [chosen], known_after(day), self.config)
        if not names or not cov[0, 0] > 0:
            return None
        return min(self.share, self.config.target_vol / math.sqrt(cov[0, 0]))

    def _sectors(self, keys: list[str], day: date) -> dict[str, str | None]:
        """Each name's sector as labelled for `day`."""
        lookup = self.data.sectors
        assert lookup is not None  # checked before the run
        out = {}
        for key in keys:
            bar = self.data.bars.get(key, {}).get(day)
            held = self.book.held.get(key)
            symbol = bar.symbol if bar else held.symbol if held else key
            out[key] = lookup.of(symbol, day, security_id=key if key != symbol else None)
        return out

    def _basket_target(
        self, day: date, following: date, current: Mapping[str, float]
    ) -> Mapping[str, float]:
        assert self.signals is not None
        rows = [
            {**row, "symbol": self.data.keys.get((row["symbol"], day), row["symbol"])}
            for row in self.signals.iter_rows(named=True)
        ]
        signals = pl.DataFrame(rows, schema=SIGNAL_SCHEMA)
        names = sorted(set(signals["symbol"].to_list()) | set(current))
        sessions = self.data.sessions
        first = sessions[max(0, bisect_right(sessions, day) - _WINDOW)]
        prices = self.data.prices.filter(
            pl.col("key").is_in(names), pl.col("date").is_between(first, day)
        ).select(pl.col("key").alias("symbol"), "date", "adj_close")
        holdings = {}
        for key, share in current.items():
            position = self.book.held[key]
            cost = sum(lot.price * lot.qty for lot in position.lots) / position.qty
            gain = position.close / float(cost) - 1
            holdings[key] = Holding(share, position.lots[0].day, gain)
        portfolio = construct(
            known_after(day),
            following,
            signals,
            prices,
            self._sectors(names, day),
            holdings,
            last_session=day,
            delisted=self.data.delisted(day),
            budget=self.share,
            config=dataclasses.replace(self.config, max_turnover=_NO_TURNOVER_LIMIT),
        )
        for warning in portfolio.warnings:
            self.book.run.notes[f"construct:{warning.split(':')[0]}"] += 1
        return portfolio.weights


def capital_share(name: str) -> float:
    """The sleeve's share of the portfolio (`config/strategies.yaml`); the rest stays in cash."""
    share = load_strategy_config(name).capital_share
    if share is None:
        raise BacktestError(f"{name} has no capital_share in config/strategies.yaml")
    return share


def _check_coverage(data: MarketData, name: str, experiment: str) -> None:
    if name not in _BASKETS:
        return
    if data.universe is None or data.universe.is_empty():
        raise BacktestError(f"{name} needs a point-in-time universe table")
    for stamp in data.universe["coverage"].unique().to_list():
        require_full(stamp, f"{experiment} (universe table)")
    _check_labels(data, experiment)


def _check_labels(data: MarketData, experiment: str) -> None:
    """Refuse a basket run on a universe too thinly labelled for the sector cap. Judged on every
    month the run can read before the holdout; holdout months are not read to decide."""
    universe, lookup = data.universe, data.sectors
    assert universe is not None
    if lookup is None:
        raise BacktestError(f"{experiment}: a basket strategy needs sector labels")
    first = min((d for d in data.sessions if d >= COSTS_FROM), default=COSTS_FROM)
    # a table is usable from the day after `asof`: the one in force on `first` is before it
    before = universe.filter(pl.col("asof") < first)["asof"].max()
    read = universe.filter(pl.col("asof") < holdout_start())
    if before is not None:
        read = read.filter(pl.col("asof") >= before)
    ids = read["security_id"] if "security_id" in read.columns else [None] * read.height
    names: Counter[date] = Counter()
    labelled: Counter[date] = Counter()
    for asof, symbol, sid in zip(read["asof"], read["symbol"], ids, strict=True):
        names[asof] += 1
        labelled[asof] += lookup.of(symbol, asof, security_id=sid) is not None
    share = {asof: labelled[asof] / count for asof, count in names.items()}
    if not share:
        raise BacktestError(f"{experiment}: no month of the universe to check for sector labels")
    thin = sorted((value, asof) for asof, value in share.items() if value < MIN_LABELLED)
    if thin:
        worst, month = thin[0]
        raise BacktestError(
            f"{experiment}: {len(thin)} of {len(share)} months have under {MIN_LABELLED:.0%} "
            f"of the universe labelled with a sector (lowest {worst:.0%} on {month})"
        )


def backtest(
    name: str,
    data: MarketData,
    *,
    coverage: Coverage | str,
    experiment: str,
    strategy: Any = None,
    config: costs.CostsConfig | None = None,
    capital: Decimal | None = None,
    ladder: bool = True,
) -> BacktestRun:
    """Run strategy `name` over `data`. `coverage` has no default: anything but `full` raises
    `SurvivorOnlyError` before a return is computed."""
    require_full(coverage, experiment)
    _check_coverage(data, name, experiment)
    if name not in STRATEGIES:
        raise BacktestError(f"unknown strategy {name!r}; known: {sorted(STRATEGIES)}")
    if capital is None:
        limits = yaml.safe_load(RISK_LIMITS_FILE.read_text(encoding="utf-8"))
        capital = Decimal(str(limits["capital"]["paper_capital_inr"]))
    run = BacktestRun(name, Coverage(coverage), experiment, capital)
    _simulate(
        run,
        data,
        strategy or STRATEGIES[name](),
        config or costs.CostsConfig.load(),
        ladder=ladder,
    )
    return run


def _simulate(
    run: BacktestRun,
    data: MarketData,
    strategy: Any,
    config: costs.CostsConfig,
    *,
    ladder: bool,
) -> None:
    sessions = [d for d in data.sessions if d >= COSTS_FROM]
    if len(sessions) < _TWO:
        raise BacktestError("fewer than two sessions from the start of the cost table")
    book = _Book(run, data, config)
    decider = _Decider(strategy, loaded(data, strategy), book, ladder=ladder)
    orders: list[Order] = []
    previous: date | None = None
    for index, day in enumerate(sessions):
        book.start_day(day)
        decider.split(day)
        if previous is not None and _fy(previous) != _fy(day):
            book.assess_tax(_fy(previous))
        _fill(book, orders, day)
        decider.stopped(book.check_stops(day))
        orders = []
        last = index == len(sessions) - 1
        if last:
            book.liquidate(day)
        else:
            book.mark(day)
            orders = decider.orders(day, sessions[index + 1], index)
        run.min_cash = min(run.min_cash, book.cash)
        if decider.has_viewed:
            run.equity.append((day, float(book.equity())))
        previous = day
    if len(run.equity) < _TWO:
        raise BacktestError(f"{run.strategy} never had a view: {dict(run.notes)}")


def _fill(book: _Book, orders: list[Order], day: date) -> None:
    """Yesterday's orders at today's open: sells, then tax due, then buys."""
    for key, qty, reason in orders:
        if qty < 0 and key in book.held:
            bar = book.data.bars[key].get(day)
            if bar is None or bar.open <= 0:
                book.run.notes["order_expired_no_price"] += 1
            else:
                book.sell(key, -qty, day, bar.open, reason)
    taxed = book.pay_tax(day)
    for key, qty, reason in orders:
        if qty > 0 and key not in taxed:
            book.buy(key, qty, day, reason)


def loaded(data: MarketData, strategy: Any) -> MarketData:
    """`data` with only the features this strategy reads, held in memory."""
    if strategy.name in _BASKETS:
        assert data.universe is not None
        symbols = set(data.universe["symbol"].to_list()) | set(data.prices["symbol"].to_list())
        symbols |= set(costs.CostsConfig.load().etf_instruments)
    else:
        symbols = set(strategy.symbols)
    names = [
        "ret_1m",
        "ret_3m",
        "ret_6m",
        "ret_12m",
        "ret_3m_skip1",
        "ret_6m_skip1",
        "ret_12m_skip1",
        "vol_60d",
        "ma200_dist",
        "adv_20d",
    ]
    return dataclasses.replace(data, features=data.features.subset(symbols, names))
