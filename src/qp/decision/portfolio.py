"""Signals to target weights (P1-07, system spec §5, ADR 0007).

A pure function of its arguments: the same call serves backtest, paper and live. Prices after
`asof` are dropped before anything reads them (`date` D is known at 16:30 IST of D). `sectors` and
`hard_exits` must be what was known at `asof`: that is the caller's job.

Order of work:

1. Candidates: signals with confidence > 0, not a hard exit, with a fresh price and enough
   history. Fewer than `min_holdings` means no view: no new buys, the book is kept.
2. Weights proportional to confidence / volatility, filling `budget`, then capped and scaled
   down to the volatility target. Never scaled up, so no leverage. Clipped weight stays in cash.
3. Trading rules on the difference from the current book: tax-aware hold, no averaging down,
   no-trade band, turnover limit. Hard exits skip all of them.
4. Caps and the volatility target are applied again, last, so they always hold. Those cuts
   reduce risk and are not held back by the turnover limit or the tax hold.

Unknown sector: a name with no sector could belong to any of them, so every sector's weight PLUS
all unknown-sector weight must stay within the sector cap. With no sector data at all the whole
book is held to that cap (30%).
"""

from __future__ import annotations

import math
from calendar import monthrange
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl
import yaml

from qp.features.compute import CLOSE_KNOWN, IST_OFFSET, TRADING_DAYS_A_YEAR
from qp.strategies.base import SIGNAL_SCHEMA
from qp.validation import costs

_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
RISK_LIMITS_FILE = _CONFIG_DIR / "risk_limits.yaml"
VALIDATION_FILE = _CONFIG_DIR / "validation.yaml"
# Annual volatility assumed for a held name we cannot estimate, at correlation 1 with the rest.
FALLBACK_VOL = 0.40
_EPS = 1e-12
_DUST = 1e-9  # weights and differences below this are floating-point noise

Matrix = npt.NDArray[np.float64]


@dataclass(frozen=True)
class PortfolioConfig:
    """Limits from `config/risk_limits.yaml`; the last four are not in it (see docs/proposals)."""

    max_weight_per_stock: float = 0.10
    max_sector_weight: float = 0.30
    min_holdings: int = 15
    target_vol: float = 0.15
    max_turnover: float = 0.25  # gross traded value (buys plus sells) over portfolio value
    tax_hold_days: int = 30
    ewma_lambda: float = 0.97
    cov_window: int = 252
    min_observations: int = 60
    min_resize_weight: float = 0.005

    @classmethod
    def load(cls, path: Path = RISK_LIMITS_FILE) -> PortfolioConfig:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
        position = raw["position"]
        return cls(
            max_weight_per_stock=float(position["max_weight_per_stock"]),
            max_sector_weight=float(position["max_sector_weight"]),
            min_holdings=int(position["min_holdings_momentum_sleeve"]),
            target_vol=float(raw["portfolio"]["target_annual_volatility"]),
            max_turnover=float(raw["portfolio"]["max_daily_turnover_fraction"]),
            tax_hold_days=int(raw["rebalance"]["tax_aware_hold_days"]),
        )


@dataclass(frozen=True)
class Holding:
    """A current position. `entry_date` is the oldest lot's buy date (sells are first in, first
    out); `unrealised_return` is last close over average cost, minus 1."""

    weight: float
    entry_date: date
    unrealised_return: float


@dataclass(frozen=True)
class Portfolio:
    weights: dict[str, float]  # fraction of portfolio value; the rest is cash
    trades: dict[str, float]  # target weight minus current weight, non-zero only
    reasons: dict[str, tuple[str, ...]]
    ex_ante_vol: float
    turnover: float
    warnings: tuple[str, ...]


def long_term_from(entry: date) -> date:
    """The first sale date taxed as long-term: more than 12 calendar months after `entry`."""
    year = entry.year + 1
    mark = date(year, entry.month, min(entry.day, monthrange(year, entry.month)[1]))
    return mark + timedelta(days=1)


def round_trip_cost_fraction(
    value: Decimal, price: Decimal, on_date: date, *, slippage_per_side: float | None = None
) -> float:
    """Buy and sell charges, DP charge and slippage on a share trade of `value` rupees."""
    if slippage_per_side is None:
        raw = yaml.safe_load(VALIDATION_FILE.read_text(encoding="utf-8"))
        slippage_per_side = float(raw["costs"]["slippage_per_side"])
    qty = max(1, int(value / price))
    total = (
        costs.charges("buy", qty, price, "NSE_EQ_DELIVERY", on_date, instrument="share").total
        + costs.charges("sell", qty, price, "NSE_EQ_DELIVERY", on_date, instrument="share").total
        + costs.settlement_charges(1, on_date).total
    )
    return float(total / (price * qty)) + 2 * slippage_per_side


def ewma_covariance(
    prices: pl.DataFrame, symbols: list[str], asof: datetime, config: PortfolioConfig
) -> tuple[list[str], Matrix]:
    """Annualised zero-mean EWMA covariance of daily returns (`symbol`, `date`, `adj_close`).

    Returns the symbols it could estimate (enough history and a price on the latest session) and
    their matrix. A missing day inside the window takes that day's mean return of the others.
    """
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    close_known = (
        pl.col("date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
        + pl.duration(hours=CLOSE_KNOWN.hour, minutes=CLOSE_KNOWN.minute)
        - pl.duration(seconds=int(IST_OFFSET.total_seconds()))
    )
    known = prices.filter(
        pl.col("symbol").is_in(symbols),
        close_known <= asof,
        pl.col("adj_close") > 0,
    )
    if known.select("symbol", "date").is_duplicated().any():
        raise ValueError("duplicate (symbol, date) rows in prices")
    if known.is_empty():
        return [], np.zeros((0, 0))
    returns = known.sort("symbol", "date").with_columns(
        (pl.col("adj_close") / pl.col("adj_close").shift(1).over("symbol") - 1).alias("ret")
    )
    dates = returns["date"].unique().sort().tail(config.cov_window)
    returns = returns.filter(pl.col("date").is_in(dates.implode()))
    latest = dates[-1]
    enough = (
        returns.group_by("symbol")
        .agg(pl.col("ret").count().alias("n"), pl.col("date").max().alias("last"))
        .filter(pl.col("n") >= config.min_observations, pl.col("last") == latest)
    )
    names = sorted(enough["symbol"].to_list())
    if not names:
        return [], np.zeros((0, 0))
    wide = returns.pivot(on="symbol", index="date", values="ret").sort("date")
    table = wide.drop("date").select(sorted(c for c in wide.columns if c != "date")).to_numpy()
    mask = np.isnan(table)
    seen = (~mask).sum(axis=1)
    mean = np.where(mask, 0.0, table).sum(axis=1) / np.maximum(seen, 1)
    filled = np.where(mask, mean[:, None], table)
    order = sorted(c for c in wide.columns if c != "date")
    matrix = filled[:, [order.index(n) for n in names]]
    decay = config.ewma_lambda ** np.arange(len(matrix) - 1, -1, -1, dtype=np.float64)
    cov = (matrix * decay[:, None]).T @ matrix / decay.sum() * TRADING_DAYS_A_YEAR
    return names, cov


def _volatility(weights: Mapping[str, float], names: list[str], cov: Matrix) -> float:
    vector = np.array([weights.get(n, 0.0) for n in names])
    known = math.sqrt(max(float(vector @ cov @ vector), 0.0))
    estimated = set(names)
    return known + FALLBACK_VOL * sum(w for s, w in weights.items() if s not in estimated)


def _shrink(
    out: dict[str, float], members: list[str], limit: float, protected: frozenset[str]
) -> None:
    """Bring `members` within `limit`, in place: unprotected names give way first."""
    total = sum(out[s] for s in members)
    if total <= limit:
        return
    fixed = sum(out[s] for s in members if s in protected)
    free_factor = max(limit - fixed, 0.0) / (total - fixed) if total > fixed else 0.0
    fixed_factor = min(limit / fixed, 1.0) if fixed > 0 else 1.0
    for symbol in members:
        out[symbol] *= fixed_factor if symbol in protected else free_factor


def _limit(
    weights: Mapping[str, float],
    *,
    sectors: Mapping[str, str | None],
    budget: float,
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
    protected: frozenset[str] = frozenset(),
) -> dict[str, float]:
    """Cut weights until the stock, sector, budget and volatility limits hold. Never raises one."""
    out = {s: min(w, config.max_weight_per_stock) for s, w in weights.items() if w > 0}
    cap = config.max_sector_weight
    unknown = [s for s in out if not sectors.get(s)]
    _shrink(out, unknown, cap, protected)
    groups: dict[str, list[str]] = {}
    for symbol in out:
        sector = sectors.get(symbol)
        if sector:
            groups.setdefault(sector, []).append(symbol)
    for _, members in sorted(groups.items()):
        _shrink(out, [*members, *unknown], cap, protected)
    _shrink(out, list(out), budget, protected)
    return _to_target_vol(out, risk, config.target_vol, protected)


def _to_target_vol(
    weights: dict[str, float],
    risk: tuple[list[str], Matrix],
    target: float,
    protected: frozenset[str],
) -> dict[str, float]:
    names, cov = risk
    if _volatility(weights, names, cov) <= target:
        return weights
    fixed = {s: w for s, w in weights.items() if s in protected}
    if _volatility(fixed, names, cov) > target:
        factor = target / _volatility(weights, names, cov)
        return {s: w * factor for s, w in weights.items()}

    def scaled(factor: float) -> dict[str, float]:
        return {s: w if s in protected else w * factor for s, w in weights.items()}

    low, high = 0.0, 1.0  # `low` is always within the target
    for _ in range(50):
        middle = (low + high) / 2
        if _volatility(scaled(middle), names, cov) <= target:
            low = middle
        else:
            high = middle
    return scaled(low)


def _check_inputs(signals: pl.DataFrame, holdings: Mapping[str, Holding], budget: float) -> None:
    if not 0 < budget <= 1:
        raise ValueError(f"budget must be in (0, 1], got {budget!r}")
    if not set(SIGNAL_SCHEMA) <= set(signals.columns):
        raise ValueError(f"signals need columns {list(SIGNAL_SCHEMA)}")
    if signals["symbol"].is_duplicated().any():
        raise ValueError("duplicate symbol in signals")
    confidence = signals["confidence"]
    if confidence.null_count() or not all(0 <= c <= 1 for c in confidence.to_list()):
        raise ValueError("confidence must be between 0 and 1")
    for symbol, held in holdings.items():
        if not (math.isfinite(held.weight) and held.weight >= 0):
            raise ValueError(f"{symbol}: weight must be zero or more, got {held.weight!r}")


def construct(  # noqa: PLR0917 (the arguments are the inputs of one decision)
    asof: datetime,
    trade_date: date,
    signals: pl.DataFrame,
    prices: pl.DataFrame,
    sectors: Mapping[str, str | None],
    holdings: Mapping[str, Holding] | None = None,
    *,
    hard_exits: frozenset[str] = frozenset(),
    expected_gain: Mapping[str, float] | None = None,
    round_trip_cost: float | Mapping[str, float] = 0.0,
    budget: float = 1.0,
    config: PortfolioConfig | None = None,
) -> Portfolio:
    """Target weights for the session `trade_date`, decided with what was known at `asof`.

    `signals` follows `SIGNAL_SCHEMA`. `expected_gain` is the expected benefit of trading a name,
    and `round_trip_cost` its cost, both as fractions of the traded value; a name without an
    estimate is only held back when it is a resize below `min_resize_weight`. `budget` is the
    share of the portfolio this sleeve may use.
    """
    config = config or PortfolioConfig()
    held = dict(holdings or {})
    _check_inputs(signals, held, budget)
    current = {s: h.weight for s, h in held.items() if h.weight > 0}
    wanted = {
        str(row["symbol"]): float(row["confidence"])
        for row in signals.iter_rows(named=True)
        if row["confidence"] > 0 and row["symbol"] not in hard_exits
    }
    risk = ewma_covariance(prices, sorted(set(wanted) | set(current)), asof, config)
    vols = {n: math.sqrt(risk[1][i, i]) for i, n in enumerate(risk[0])}
    candidates = {s: c for s, c in wanted.items() if vols.get(s, 0.0) > 0}

    reasons: dict[str, list[str]] = {}
    warnings: list[str] = []

    def note(symbol: str, reason: str) -> None:
        reasons.setdefault(symbol, []).append(reason)

    if len(candidates) < config.min_holdings:  # no view: keep the book
        warnings.append("too_few_candidates")
        desired = dict(current)
    else:
        raw = {s: c / vols[s] for s, c in candidates.items()}
        scale = budget / sum(raw.values())
        desired = _limit(
            {s: w * scale for s, w in raw.items()},
            sectors=sectors,
            budget=budget,
            risk=risk,
            config=config,
        )
        for symbol in desired:
            note(symbol, "signal")

    tax_held = _position_rules(desired, held, hard_exits, trade_date, config=config, note=note)
    _apply_band(
        desired,
        current,
        hard_exits=hard_exits,
        expected_gain=expected_gain,
        round_trip_cost=round_trip_cost,
        config=config,
        note=note,
    )
    if _limit_turnover(desired, current, hard_exits, config.max_turnover):
        warnings.append("turnover_limited")

    final = _limit(
        desired,
        sectors=sectors,
        budget=budget,
        risk=risk,
        config=config,
        protected=tax_held,
    )
    for symbol, weight in desired.items():
        if final.get(symbol, 0.0) < weight - _DUST:
            note(symbol, "limit_cut")
    final = {s: w for s, w in sorted(final.items()) if w > _DUST}
    trades = {
        s: final.get(s, 0.0) - current.get(s, 0.0)
        for s in sorted(set(final) | set(current))
        if abs(final.get(s, 0.0) - current.get(s, 0.0)) > _DUST
    }
    if any(not sectors.get(s) for s in set(wanted) | set(current)):
        warnings.append("unknown_sector")
    if final and len(final) < config.min_holdings:
        warnings.append("below_min_holdings")
    return Portfolio(
        weights=final,
        trades=trades,
        reasons={s: tuple(r) for s, r in sorted(reasons.items())},
        ex_ante_vol=_volatility(final, *risk),
        turnover=sum(abs(d) for d in trades.values()),
        warnings=tuple(warnings),
    )


def _position_rules(
    desired: dict[str, float],
    held: Mapping[str, Holding],
    hard_exits: frozenset[str],
    trade_date: date,
    *,
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> frozenset[str]:
    """Tax-aware hold, no averaging down and hard exits, in place. Returns the tax-held names."""
    tax_held = set()
    for symbol, position in held.items():
        now = position.weight
        if now <= 0 or symbol in hard_exits:
            continue
        target = desired.get(symbol, 0.0)
        days_left = (long_term_from(position.entry_date) - trade_date).days
        gaining = position.unrealised_return > 0
        if target < now and gaining and 0 < days_left <= config.tax_hold_days:
            desired[symbol] = now
            tax_held.add(symbol)
            note(symbol, "tax_hold")
        elif target > now and position.unrealised_return < 0:
            desired[symbol] = now
            note(symbol, "no_averaging_down")
    for symbol in hard_exits:
        desired.pop(symbol, None)
        if symbol in held:
            note(symbol, "hard_exit")
    return frozenset(tax_held)


def _limit_turnover(
    desired: dict[str, float],
    current: Mapping[str, float],
    hard_exits: frozenset[str],
    limit: float,
) -> bool:
    """Scale discretionary trades, in place, to what hard exits leave of the limit."""
    forced = sum(current.get(s, 0.0) for s in hard_exits)
    deltas = {
        s: desired.get(s, 0.0) - current.get(s, 0.0)
        for s in sorted(set(desired) | set(current))
        if s not in hard_exits
    }
    asked = sum(abs(d) for d in deltas.values())
    room = max(limit - forced, 0.0)
    if asked <= room + _DUST:
        return False
    desired.clear()
    desired.update({s: current.get(s, 0.0) + d * room / asked for s, d in deltas.items()})
    return True


def _apply_band(
    desired: dict[str, float],
    current: Mapping[str, float],
    *,
    hard_exits: frozenset[str],
    expected_gain: Mapping[str, float] | None,
    round_trip_cost: float | Mapping[str, float],
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> None:
    """Undo, in place, trades that are not worth their cost. A new name needed to reach
    `min_holdings` is bought anyway."""
    gains = expected_gain or {}
    held_after = sum(1 for s, w in desired.items() if w > _EPS)
    # Visited worst gain first, so entries kept to reach the minimum are the most worthwhile ones.
    order = sorted(set(desired) | set(current), key=lambda s: (-gains.get(s, math.inf), s))
    for symbol in reversed(order):
        now, target = current.get(symbol, 0.0), desired.get(symbol, 0.0)
        if symbol in hard_exits or abs(target - now) <= _EPS:
            continue
        gain = gains.get(symbol)
        if gain is None:
            skip = now > 0 and target > 0 and abs(target - now) < config.min_resize_weight
        else:
            cost = (
                round_trip_cost[symbol] if isinstance(round_trip_cost, Mapping) else round_trip_cost
            )
            skip = gain < cost
        if not skip:
            continue
        if now == 0:
            if held_after <= config.min_holdings:
                continue
            held_after -= 1
            desired.pop(symbol)
        else:
            if target == 0:
                held_after += 1
            desired[symbol] = now
        note(symbol, "no_trade_band")
