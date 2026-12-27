"""Signals to target weights (P1-07, system spec §5, ADR 0007).

A pure function of its arguments: the same call serves backtest, paper and live. Prices after
`asof` are dropped before anything reads them (`date` D is known at 16:30 IST of D). `sectors`,
`hard_exits` and `delisted` must be what was known at `asof`: that is the caller's job.

Order of work:

1. Candidates: signals with confidence > 0, not a hard exit, with a fresh price and enough
   history. Fewer than `min_holdings` means no view: no new buys, the book is kept.
2. Weights proportional to confidence / volatility (at least `VOL_FLOOR`), filling `budget`,
   then capped and scaled down to the volatility target. Never scaled up, so no leverage.
   Clipped weight stays in cash.
3. Trading rules on the difference from the current book: tax-aware hold, no averaging down,
   no-trade band. Buys are then shrunk to what the allowed sells make room for, and the turnover
   limit applies. Hard exits skip all of them. A book inside every limit, with no hard exit, never
   trades more than the turnover limit.
4. Caps and the volatility target are applied again, last, so they always hold. Those cuts
   reduce risk and are not held back by the turnover limit or the tax hold.

Unknown sector: a name with no sector could belong to any of them, so every sector's weight PLUS
all unknown-sector weight must stay within the sector cap. With no sector data at all the whole
book is held to that cap (30%).

Defensive mode: the positive-confidence signals are exactly `safe_etf`. Stocks are sold to 0 and
`safe_etf` bought up to the budget, within the turnover limit (stock sells first), ignoring the
tax hold and the no-trade band. A `safe_etf` in `delisted` is not bought.

In every mode `safe_etf` is exempt from the stock and sector caps, the minimum count,
averaging-down, the tax hold and the volatility-history rule; it counts to the budget and its
estimated volatility (0 if flat) counts to the portfolio's.

A held name without a price on `last_session` (suspended, or missing from the data) is not traded
at all, hard exits included: its weight stays as it is and `reasons` says why. It counts to every
limit, so it can block buys.

A held name without a volatility estimate (under `min_observations` returns, no price, or a
stock whose price is flat over the whole window) counts
at `FALLBACK_VOL` against buys only: no more is bought than that allows. It never causes another
name to be sold or turnover past the limit, so `ex_ante_vol` can be over the target.

A held, priced name that cannot be sized (no estimate) and is still signalled,
or has no view (no signals, too few candidates, or a day of bad prices), is kept, neither bought
nor sold by the signals. Unsignalled with a view, it is sold like any other. Hard exits,
defensive mode and the stock, sector and budget caps still apply. `prices` should be keyed by
company, like the features: per-symbol history restarts at a rename.

If more than `MAX_UNPRICED_SHARE` of the held book (two names or more) is unpriced, the book is
halted: only priced hard exits and, in defensive mode, stock sells go through. No buys, signal
sells or limit trims. Time never lifts the halt: only names in `delisted` (merged or delisted,
as the caller knows) are left out of that share. Names with no price for over `MAX_STALE_DAYS`
are reported as `long_unpriced:<symbol>` warnings. If no price at all is from `last_session`, or
`last_session` is over `MAX_STALE_DAYS` old, nothing is traded.

A bad price in the covariance window raises, unless something must be sold (a held hard exit, or
defensive mode). Then the bad rows are dropped, those sales go ahead, and no stock is bought.

The caller's duties:

- `last_session` is the last session completed at `asof`: `NseCalendar.last_completed_session` in
  the daily run, the market's own trading dates in a backtest (the holiday file starts in 2026).
- Call `construct` every session until the target is reached: one call trades at most the
  turnover limit.
- Do not feed `IndexTrendFilter` rows in as signals: pass one momentum sleeve's signals.
- `holdings` are only that sleeve's positions.
- Only `confidence` sets the weights; `score` is not used.
"""

from __future__ import annotations

import math
from calendar import monthrange
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import polars as pl
import yaml

from qp.features.compute import CLOSE_KNOWN, IST_OFFSET, TRADING_DAYS_A_YEAR, known_after
from qp.strategies.base import SIGNAL_SCHEMA
from qp.validation import costs

_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
RISK_LIMITS_FILE = _CONFIG_DIR / "risk_limits.yaml"
VALIDATION_FILE = _CONFIG_DIR / "validation.yaml"
# Annual volatility assumed for a held name we cannot estimate, at correlation 1 with the rest.
FALLBACK_VOL = 0.40
# Annual volatility below which a candidate is not sized any larger. A nearly flat price (a
# pinned offer, a stuck feed) would otherwise take almost all the raw weight.
VOL_FLOOR = 0.10
_EPS = 1e-12
_DUST = 1e-9  # weights and differences below this are floating-point noise
# No dust sells, and no limit is ever exceeded for it. A partial sell of at most TRIM_TOLERANCE (of
# portfolio value) is skipped if every limit holds without it. A held book that has drifted over a
# stock cap, sector cap or the volatility target is trimmed that far below the limit, so the next
# small drift sells nothing.
TRIM_TOLERANCE = 0.001
VOL_TOLERANCE = 0.0025  # annualised volatility, absolute
MAX_STALE_DAYS = 10  # calendar days; NSE is never shut this long
MAX_UNPRICED_SHARE = 0.20  # of the held value, without a fresh price: more is a data fault
MAX_RETURN = 1e6  # a daily return above this is a bad price, not a move
_OPEN = time(9, 15)  # IST: the continuous session opens

Matrix = npt.NDArray[np.float64]


@dataclass(frozen=True)
class PortfolioConfig:
    """Limits from `config/risk_limits.yaml`; the last four before `safe_etf` are not in it (see
    docs/proposals)."""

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
    safe_etf: str = "LIQUIDBEES"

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
            safe_etf=str(raw["kill_switch"]["safe_etf"]),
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
    symbol: str,
    value: Decimal,
    price: Decimal,
    on_date: date,
    *,
    slippage_per_side: float | None = None,
) -> float:
    """Buy and sell charges, DP charge and slippage on a trade of `value` rupees in `symbol`."""
    if slippage_per_side is not None and not (
        math.isfinite(slippage_per_side) and slippage_per_side >= 0
    ):
        raise ValueError(f"slippage_per_side must be zero or more, got {slippage_per_side!r}")
    if slippage_per_side is None:
        raw = yaml.safe_load(VALIDATION_FILE.read_text(encoding="utf-8"))
        slippage_per_side = float(raw["costs"]["slippage_per_side"])
    qty = max(1, int(value / price))
    cfg = costs.CostsConfig.load()
    kind: costs.Instrument = (
        costs.etf_instrument(symbol, cfg) if symbol in cfg.etf_instruments else "share"
    )
    sides: tuple[costs.Side, costs.Side] = ("buy", "sell")
    total = sum(
        (
            costs.charges(
                side, qty, price, "NSE_EQ_DELIVERY", on_date, cfg, instrument=kind, symbol=symbol
            ).total
            for side in sides
        ),
        costs.settlement_charges(1, on_date, config=cfg).total,
    )
    return float(total / (price * qty)) + 2 * slippage_per_side


def _known_at(asof: datetime) -> pl.Expr:
    """Whether the close of the row's `date` is known at `asof`."""
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    close_known = (
        pl.col("date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
        + pl.duration(hours=CLOSE_KNOWN.hour, minutes=CLOSE_KNOWN.minute)
        - pl.duration(seconds=int(IST_OFFSET.total_seconds()))
    )
    return close_known <= asof


def _known_prices(
    prices: pl.DataFrame, symbols: list[str], asof: datetime, config: PortfolioConfig
) -> tuple[pl.DataFrame, list[str]]:
    """The usable rows of `symbols` known at `asof`, and the names with a bad price in the
    window."""
    known = prices.filter(pl.col("symbol").is_in(symbols), _known_at(asof))
    if known.select("symbol", "date").is_duplicated().any():
        raise ValueError("duplicate (symbol, date) rows in prices")
    window = known["date"].unique().sort().tail(config.cov_window + 1)
    price = pl.col("adj_close")
    usable = (price.is_finite() & (price > 0)).fill_null(False)
    bad = known.filter(pl.col("date").is_in(window.implode()), ~usable)
    return known.filter(usable), sorted(bad["symbol"].unique().to_list())


def _absurd_jumps(known: pl.DataFrame, config: PortfolioConfig) -> list[str]:
    """Names with a return in the window that no market makes: it would overflow the covariance."""
    window = known["date"].unique().sort().tail(config.cov_window)
    change = pl.col("adj_close") / pl.col("adj_close").shift(1).over("symbol")
    jumps = known.sort("symbol", "date").filter(
        change > MAX_RETURN, pl.col("date").is_in(window.implode())
    )
    return sorted(jumps["symbol"].unique().to_list())


def _bad_price_error(names: list[str]) -> ValueError:
    return ValueError(f"non-finite, non-positive or absurd price for {names}")


def _usable_prices(
    prices: pl.DataFrame,
    symbols: list[str],
    asof: datetime,
    config: PortfolioConfig,
    *,
    selling: bool,
) -> tuple[pl.DataFrame, bool]:
    """The known prices, and whether bad ones were left out. Bad ones raise unless `selling`."""
    known, bad = _known_prices(prices, symbols, asof, config)
    jumped = _absurd_jumps(
        known, config
    )  # which side of the jump is wrong is unknown: drop the name
    if (bad or jumped) and not selling:
        raise _bad_price_error(sorted({*bad, *jumped}))
    return known.filter(~pl.col("symbol").is_in(jumped)), bool(bad or jumped)


def ewma_covariance(
    prices: pl.DataFrame,
    symbols: list[str],
    asof: datetime,
    config: PortfolioConfig,
    *,
    unpriced: frozenset[str] = frozenset(),
) -> tuple[list[str], Matrix]:
    """Annualised zero-mean EWMA covariance of daily returns (`symbol`, `date`, `adj_close`).

    Returns the symbols it could estimate (enough history and a price on the latest session) and
    their matrix. A missing day inside the window takes that day's mean return of the others.
    `unpriced` names need the history but not the latest price.
    """
    known, bad = _known_prices(prices, symbols, asof, config)
    if bad:
        raise _bad_price_error(bad)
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
        .filter(
            pl.col("n") >= config.min_observations,
            (pl.col("last") == latest) | pl.col("symbol").is_in(sorted(unpriced)),
        )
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
    with np.errstate(over="ignore", invalid="ignore"):
        cov = (matrix * decay[:, None]).T @ matrix / decay.sum() * TRADING_DAYS_A_YEAR
    if not np.isfinite(cov).all():
        raise ValueError("covariance is not finite: check the prices")
    return names, cov


def _volatility(
    weights: Mapping[str, float],
    names: list[str],
    cov: Matrix,
    safe_etf: str,
    *,
    uncounted: frozenset[str] = frozenset(),
) -> float:
    """Names without an estimate count at `FALLBACK_VOL`, except `safe_etf` and `uncounted`."""
    vector = np.array([weights.get(n, 0.0) for n in names])
    known = math.sqrt(max(float(vector @ cov @ vector), 0.0))
    estimated = set(names)
    return known + FALLBACK_VOL * sum(
        w for s, w in weights.items() if s not in estimated | uncounted and s != safe_etf
    )


def _without_flat(risk: tuple[list[str], Matrix], safe_etf: str) -> tuple[list[str], Matrix]:
    """`risk` without the stocks that never moved: zero is no estimate of a stock's volatility."""
    names, cov = risk
    keep = [i for i, n in enumerate(names) if cov[i, i] > 0 or n == safe_etf]
    return [names[i] for i in keep], cov[np.ix_(keep, keep)]


def _unestimated(held: Iterable[str], names: list[str], safe_etf: str) -> frozenset[str]:
    """Held names with no volatility estimate. They never count towards a sale."""
    return frozenset(held) - set(names) - {safe_etf}


def _shrink(
    out: dict[str, float],
    members: list[str],
    limit: float,
    protected: frozenset[str],
    *,
    drifted: Mapping[str, float] | None = None,
    unpriced: frozenset[str] = frozenset(),
) -> None:
    """Bring `members` within `limit`, in place: unprotected names give way first, `unpriced` ones
    never. If the holdings `drifted` are themselves over the limit, cut `TRIM_TOLERANCE` further."""
    total = sum(out[s] for s in members)
    if total <= limit:
        return
    if drifted and sum(drifted.get(s, 0.0) for s in members) > limit + _DUST:
        limit -= TRIM_TOLERANCE
    stuck = sum(out[s] for s in members if s in unpriced)
    limit, total = max(limit - stuck, 0.0), total - stuck
    members = [s for s in members if s not in unpriced]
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
    held: Mapping[str, float] | None = None,
    unpriced: frozenset[str] = frozenset(),
    unsized: frozenset[str] = frozenset(),
) -> dict[str, float]:
    """Cut weights until the stock, sector, budget and volatility limits hold. Never raises one.
    `held` is the current book, for the drift trims. `unpriced` weights are never cut; `unsized`
    ones are not cut for volatility."""
    safe = config.safe_etf
    current = held or {}
    most = config.max_weight_per_stock
    out = {s: w for s, w in weights.items() if w > 0}
    for symbol, weight in out.items():
        if symbol != safe and symbol not in unpriced and weight > most:
            drifted = current.get(symbol, 0.0) > most + _DUST
            out[symbol] = most - TRIM_TOLERANCE if drifted else most
    cap = config.max_sector_weight
    stocks = [s for s in out if s != safe]
    unknown = [s for s in stocks if not sectors.get(s)]
    _shrink(out, unknown, cap, protected, drifted=current, unpriced=unpriced)
    groups: dict[str, list[str]] = {}
    for symbol in stocks:
        sector = sectors.get(symbol)
        if sector:
            groups.setdefault(sector, []).append(symbol)
    for _, members in sorted(groups.items()):
        _shrink(out, [*members, *unknown], cap, protected, drifted=current, unpriced=unpriced)
    _shrink(out, list(out), budget, protected, unpriced=unpriced)
    return _to_target_vol(
        out,
        risk,
        config,
        protected=protected,
        current=current,
        unpriced=unpriced,
        unsized=unsized,
    )


def _to_target_vol(
    weights: dict[str, float],
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
    *,
    protected: frozenset[str],
    current: Mapping[str, float],
    unpriced: frozenset[str],
    unsized: frozenset[str],
) -> dict[str, float]:
    """Scale down to the volatility target. `safe_etf` is never scaled (selling it cuts no risk),
    nor are `unpriced` or `unsized` names. A held name without an estimate is left out of the
    measure for sales, so that a gap in the data never sells the book, and counted for buys."""
    names, cov = risk
    safe, target = config.safe_etf, config.target_vol
    blind = _unestimated(current, names, safe)

    def vol(book: Mapping[str, float], uncounted: frozenset[str] = blind) -> float:
        return _volatility(book, names, cov, safe, uncounted=uncounted)

    def cut(goal: float) -> dict[str, float]:
        never = unpriced | unsized | blind | {safe}
        keep = protected | never
        if vol({s: w for s, w in weights.items() if s in keep}) > goal:
            keep = never  # protected names alone are too risky

        def scaled(factor: float) -> dict[str, float]:
            return {s: w if s in keep else w * factor for s, w in weights.items()}

        return scaled(_bisect(lambda factor: vol(scaled(factor)) <= goal))

    out = weights
    if vol(weights) > target:
        drifted = bool(current) and vol(current) > target + _DUST
        out = cut(target - VOL_TOLERANCE if drifted else target)
    if not blind:
        return out
    # buys only as far as the book fits with every name counted
    floor = {s: w if s == safe else min(w, current.get(s, 0.0)) for s, w in out.items()}

    def bought(share: float) -> dict[str, float]:
        return {s: floor[s] + share * (w - floor[s]) for s, w in out.items()}

    def fits(share: float) -> bool:
        return vol(bought(share), frozenset()) <= target + _DUST

    return bought(_bisect(fits) if fits(0.0) else 0.0)


def _skip_dust_sells(
    final: dict[str, float],
    current: Mapping[str, float],
    *,
    desired: Mapping[str, float],
    hard_exits: frozenset[str],
    sectors: Mapping[str, str | None],
    budget: float,
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
) -> None:
    """Undo, in place, partial sells within `TRIM_TOLERANCE` that no limit requires. Cuts made by
    the last limit pass stay."""
    safe = config.safe_etf
    for symbol in sorted(final):
        now, target = current.get(symbol, 0.0), final[symbol]
        cut = target < desired.get(symbol, 0.0) - _DUST
        if cut or symbol in hard_exits or target <= _DUST or not 0 < now - target <= TRIM_TOLERANCE:
            continue
        trial = {**final, symbol: now}
        if symbol != safe:
            sector = sectors.get(symbol)
            peers = [
                sum(
                    w
                    for s, w in trial.items()
                    if s != safe and (sectors.get(s) or None) in (name, None)
                )
                for name in ({sector} if sector else {sectors.get(s) or None for s in trial})
            ]
            if now > config.max_weight_per_stock + _DUST:
                continue
            if max(peers, default=0.0) > config.max_sector_weight + _DUST:
                continue
        if sum(trial.values()) > budget + _DUST:
            continue
        blind = _unestimated(current, risk[0], safe)
        if _volatility(trial, *risk, safe, uncounted=blind) > config.target_vol + _DUST:
            continue
        final[symbol] = now


def _bisect(fits: Callable[[float], bool]) -> float:
    """The largest share in [0, 1] that fits, for a `fits` that holds at 0 and is convex."""
    if fits(1.0):
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(50):
        middle = (low + high) / 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return low


def _make_affordable(
    desired: dict[str, float],
    current: Mapping[str, float],
    *,
    hard_exits: frozenset[str],
    sectors: Mapping[str, str | None],
    budget: float,
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> bool:
    """Shrink, in place, buys that the sells the rules allow cannot make room for.

    Without this the last limit pass would sell kept names to pay for them, beyond the turnover
    limit. Increases only: what is held after the sells is the floor. The exception is the sale of
    a hedge that would put the rest over the volatility target: it is made only as far as it fits,
    which can be not at all, session after session. Returns whether that happened.
    """
    safe = config.safe_etf
    floor = {s: min(w, current.get(s, 0.0)) for s, w in desired.items()}
    extra = {s: w - floor[s] for s, w in desired.items() if w > floor[s]}
    stocks = [s for s in desired if s != safe]
    unknown = [s for s in stocks if not sectors.get(s)]
    groups = [(unknown, config.max_sector_weight)]
    for name in sorted({x for s in stocks if (x := sectors.get(s))}):
        members = [s for s in stocks if sectors.get(s) == name]
        groups.append(([*members, *unknown], config.max_sector_weight))
    groups.append((list(desired), budget))
    for members, limit in groups:
        asked = sum(extra.get(s, 0.0) for s in members)
        room = limit - sum(floor[s] for s in members)
        if asked > max(room, 0.0):
            for symbol in set(members) & set(extra):
                extra[symbol] *= max(room, 0.0) / asked

    blind = _unestimated(current, risk[0], safe)

    def fits(weights: Mapping[str, float], uncounted: frozenset[str] = frozenset()) -> bool:
        vol = _volatility(weights, *risk, safe, uncounted=uncounted)
        return vol <= config.target_vol + _DUST

    def bought(share: float) -> dict[str, float]:
        return {s: w + share * extra.get(s, 0.0) for s, w in floor.items()}

    # Selling a hedge can raise volatility: then sell less, if the book as it stands fits.
    now = {s: w for s, w in current.items() if s not in hard_exits}
    hedged = not fits(floor, blind) and fits(now, blind)
    if hedged:

        def sold(share: float) -> dict[str, float]:
            names = set(now) | set(floor)
            return {
                s: floor.get(s, 0.0)
                if s in blind  # not measured, so not held back
                else now.get(s, 0.0) + share * (floor.get(s, 0.0) - now.get(s, 0.0))
                for s in names
            }

        result = sold(_bisect(lambda share: fits(sold(share), blind)))
    else:
        result = bought(_bisect(lambda share: fits(bought(share))) if fits(floor) else 0.0)
    for symbol, weight in desired.items():
        if result.get(symbol, 0.0) < weight - _DUST:
            note(symbol, "limit_cut")
    if hedged:
        for symbol in sorted(now):
            if result[symbol] > desired.get(symbol, 0.0) + _DUST:
                note(symbol, "sell_held_by_volatility")
    desired.clear()
    desired.update(result)
    return hedged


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
        if not math.isfinite(held.unrealised_return):
            raise ValueError(f"{symbol}: unrealised_return must be finite")


def _check_estimates(
    expected_gain: Mapping[str, float] | None, round_trip_cost: float | Mapping[str, float] | None
) -> None:
    given = round_trip_cost if isinstance(round_trip_cost, Mapping) else {"all": round_trip_cost}
    for symbol, cost in given.items():
        if cost is not None and not (math.isfinite(cost) and cost >= 0):
            raise ValueError(f"{symbol}: round_trip_cost must be zero or more, got {cost!r}")
    if expected_gain is None:
        return
    if round_trip_cost is None:
        raise ValueError("round_trip_cost is required with expected_gain")
    for symbol, gain in expected_gain.items():
        if not math.isfinite(gain):
            raise ValueError(f"{symbol}: expected_gain must be finite")
        if isinstance(round_trip_cost, Mapping) and symbol not in round_trip_cost:
            raise ValueError(f"{symbol}: no round_trip_cost")


def _check_times(
    asof: datetime, trade_date: date, last_session: date, prices: pl.DataFrame
) -> None:
    """`last_session` is the newest session known at `asof`; `trade_date` opens after `asof`."""
    seen = prices.filter(_known_at(asof))["date"].max()
    if known_after(last_session) > asof:
        raise ValueError(f"last_session {last_session} is not complete at {asof}")
    if isinstance(seen, date) and seen > last_session:
        raise ValueError(f"last_session is {last_session} but the prices hold {seen}")
    opens = datetime.combine(trade_date, _OPEN).replace(tzinfo=UTC) - IST_OFFSET
    if opens <= asof:
        raise ValueError(f"trade_date {trade_date} has opened by {asof}")
    if -_days_old(trade_date, asof) > MAX_STALE_DAYS:
        raise ValueError(f"trade_date {trade_date} is not the next session after {asof}")


def _days_old(day: date, asof: datetime) -> int:
    """Calendar days from `day` to the IST date of `asof`."""
    return ((asof.astimezone(UTC) + IST_OFFSET).date() - day).days


def _unpriced_reasons(names: Iterable[str], hard_exits: frozenset[str]) -> dict[str, list[str]]:
    return {
        s: ["hard_exit_blocked_stale_prices" if s in hard_exits else "no_fresh_price"]
        for s in sorted(names)
    }


def _long_unpriced(
    prices: pl.DataFrame, unpriced: frozenset[str], asof: datetime, last_session: date
) -> frozenset[str]:
    """The `unpriced` names with no price at all within `MAX_STALE_DAYS` of `last_session`. Bad
    prices count as prices here: they are a data fault, not a delisting."""
    recent = prices.filter(
        pl.col("symbol").is_in(sorted(unpriced)),
        _known_at(asof),
        pl.col("adj_close").is_not_null(),
        pl.col("date") >= last_session - timedelta(days=MAX_STALE_DAYS),
    )
    return unpriced - set(recent["symbol"].to_list())


def _book_unpriced(
    current: Mapping[str, float], unpriced: frozenset[str], delisted: frozenset[str]
) -> bool:
    """Whether too much of the live book has no fresh price: a data fault. One name alone is a
    suspension. Unpriced `delisted` names are not part of the live book."""
    gone = unpriced & delisted
    faulty = unpriced - gone
    live = sum(w for s, w in current.items() if s not in gone)
    missing = sum(current[s] for s in faulty)
    return len(faulty) > 1 and missing > MAX_UNPRICED_SHARE * live + _DUST


def _halted(
    current: Mapping[str, float],
    risk: tuple[list[str], Matrix],
    *,
    defensive: bool,
    hard_exits: frozenset[str],
    unpriced: frozenset[str],
    budget: float,
    config: PortfolioConfig,
    warnings: list[str],
) -> Portfolio:
    """The halted book: priced hard exits and defensive stock sells only. Nothing is bought."""
    reasons = _unpriced_reasons(unpriced, hard_exits)
    exits = hard_exits - unpriced

    def note(symbol: str, reason: str) -> None:
        reasons.setdefault(symbol, []).append(reason)

    if defensive:
        warnings.append("defensive")
        final, limited = _defensive_target(
            current,
            hard_exits=exits,
            unpriced=unpriced,
            safe_fresh=False,  # holds the safe ETF as it is
            safe_buyable=False,
            budget=budget,
            config=config,
            note=note,
        )
        if limited:
            warnings.append("turnover_limited")
    else:
        final = {s: w for s, w in current.items() if s not in exits}
        for symbol in sorted(set(current) & exits):
            note(symbol, "hard_exit")
    final = {s: w for s, w in final.items() if w > _DUST}
    return _result(final, current, _volatility(final, *risk, config.safe_etf), reasons, warnings)


def _unsized(
    current: Mapping[str, float],
    vols: Mapping[str, float],
    wanted: Mapping[str, float],
    unpriced: frozenset[str],
    safe: str,
    *,
    no_view: bool,
    note: Callable[[str, str], None],
    warnings: list[str],
) -> frozenset[str]:
    """Held, priced names that cannot be sized and are kept. With a view, only those still
    signalled: the others are exits."""
    unsized = frozenset(
        s
        for s in current
        if s != safe and s not in unpriced and not vols.get(s, 0.0) > 0 and (no_view or s in wanted)
    )
    for symbol in sorted(unsized):
        note(symbol, "no_volatility_estimate")
    if unsized:
        warnings.append("no_volatility_estimate")
    return unsized


def _no_trades(
    current: Mapping[str, float],
    vol: float,
    hard_exits: frozenset[str],
    unpriced: frozenset[str],
    warnings: list[str],
) -> Portfolio:
    """The book as it stands; a hard exit held back by this is recorded."""
    reasons = _unpriced_reasons(unpriced | (set(current) & hard_exits), hard_exits)
    return _result(current, current, vol, reasons, warnings)


def _signal_target(
    candidates: Mapping[str, float],
    vols: Mapping[str, float],
    *,
    sectors: Mapping[str, str | None],
    budget: float,
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
) -> dict[str, float]:
    """Confidence over volatility, filling the budget, then capped."""
    raw = {s: c / max(vols[s], VOL_FLOOR) for s, c in candidates.items()}
    scale = budget / sum(raw.values())
    return _limit(
        {s: w * scale for s, w in raw.items()},
        sectors=sectors,
        budget=budget,
        risk=risk,
        config=config,
    )


def _book_warnings(
    symbols: list[str],
    final: Mapping[str, float],
    sectors: Mapping[str, str | None],
    config: PortfolioConfig,
) -> list[str]:
    out = []
    if any(not sectors.get(s) for s in symbols if s != config.safe_etf):
        out.append("unknown_sector")
    if 0 < len(set(final) - {config.safe_etf}) < config.min_holdings:
        out.append("below_min_holdings")
    return out


def _result(
    final: Mapping[str, float],
    current: Mapping[str, float],
    vol: float,
    reasons: Mapping[str, list[str]],
    warnings: list[str],
) -> Portfolio:
    trades = {s: final.get(s, 0.0) - current.get(s, 0.0) for s in sorted({*final, *current})}
    trades = {s: d for s, d in trades.items() if abs(d) > _DUST}
    return Portfolio(
        weights=dict(sorted(final.items())),
        trades=trades,
        reasons={s: tuple(r) for s, r in sorted(reasons.items())},
        ex_ante_vol=vol,
        turnover=sum(abs(d) for d in trades.values()),
        warnings=tuple(warnings),
    )


def construct(  # noqa: PLR0917 (the arguments are the inputs of one decision)
    asof: datetime,
    trade_date: date,
    signals: pl.DataFrame,
    prices: pl.DataFrame,
    sectors: Mapping[str, str | None],
    holdings: Mapping[str, Holding] | None = None,
    *,
    last_session: date,
    hard_exits: frozenset[str] = frozenset(),
    delisted: frozenset[str] = frozenset(),
    expected_gain: Mapping[str, float] | None = None,
    round_trip_cost: float | Mapping[str, float] | None = None,
    budget: float = 1.0,
    config: PortfolioConfig | None = None,
) -> Portfolio:
    """Target weights for the session `trade_date`, decided with what was known at `asof`.

    `last_session` is the last session completed at `asof`; only its prices are traded on.
    `signals` follows `SIGNAL_SCHEMA`. `delisted` names holdings known at `asof` to be delisted
    or merged: they are never bought, and stop counting towards the unpriced-book halt.
    `expected_gain` is the expected
    benefit of trading a name, and `round_trip_cost` its cost, both as fractions of the traded
    value; a name without an estimate is only held back when it is a resize below
    `min_resize_weight`. `budget` is the share of the portfolio this sleeve may use.
    """
    config = config or PortfolioConfig.load()
    safe = config.safe_etf
    held = dict(holdings or {})
    _check_inputs(signals, held, budget)
    _check_estimates(expected_gain, round_trip_cost)
    _check_times(asof, trade_date, last_session, prices)
    current = {s: h.weight for s, h in held.items() if h.weight > 0}
    positive = {
        str(row["symbol"]): float(row["confidence"])
        for row in signals.iter_rows(named=True)
        if row["confidence"] > 0
    }
    defensive = set(positive) == {safe}
    wanted = {s: c for s, c in positive.items() if s not in hard_exits}
    symbols = sorted(set(wanted) | set(current))
    selling = defensive or bool(hard_exits & set(current))
    known, bad = _usable_prices(prices, symbols, asof, config, selling=selling)
    if bad and not defensive:
        wanted = {}  # the exits only: nothing is bought on a day of bad data
    fresh = frozenset(known.filter(pl.col("date") == last_session)["symbol"].to_list())
    unpriced = frozenset(current) - fresh
    risk = _without_flat(ewma_covariance(known, symbols, asof, config, unpriced=unpriced), safe)
    warnings = [*(["bad_prices"] if bad else []), *(["no_fresh_price"] if unpriced else [])]
    stale = (bool(symbols) and not fresh) or _days_old(last_session, asof) > MAX_STALE_DAYS
    warnings.extend(
        f"long_unpriced:{s}" for s in sorted(_long_unpriced(prices, unpriced, asof, last_session))
    )
    if stale:
        vol = _volatility(current, *risk, safe)
        return _no_trades(current, vol, hard_exits, unpriced, [*warnings, "stale_prices"])
    if _book_unpriced(current, unpriced, delisted):
        return _halted(
            current,
            risk,
            defensive=defensive,
            hard_exits=hard_exits,
            unpriced=unpriced,
            budget=budget,
            config=config,
            warnings=[*warnings, "unpriced_book"],
        )

    reasons = _unpriced_reasons(unpriced, hard_exits)
    hard_exits -= unpriced  # they wait for a price
    vols = {n: math.sqrt(risk[1][i, i]) for i, n in enumerate(risk[0])}
    candidates = {
        s: c
        for s, c in wanted.items()
        if s != safe and s not in unpriced | delisted and vols.get(s, 0.0) > 0
    }

    def note(symbol: str, reason: str) -> None:
        reasons.setdefault(symbol, []).append(reason)

    no_view = not defensive and len(candidates) < config.min_holdings
    unsized = _unsized(
        current, vols, wanted, unpriced, safe, no_view=no_view, note=note, warnings=warnings
    )
    stays = delisted & set(current) & set(wanted) - unpriced  # not bought, nor sold for that
    barred = delisted & {safe} & fresh if defensive else frozenset()
    for symbol in sorted(stays | barred):
        note(symbol, "delisted")

    tax_held: frozenset[str] = frozenset()
    if defensive:
        warnings.append("defensive")
        desired, limited = _defensive_target(
            current,
            hard_exits=hard_exits,
            unpriced=unpriced,
            safe_fresh=safe in fresh,
            safe_buyable=safe not in delisted,
            budget=budget,
            config=config,
            note=note,
        )
    else:
        desired, tax_held, limited = _sleeve_target(
            candidates,
            vols,
            held,
            trade_date=trade_date,
            hard_exits=hard_exits,
            unpriced=unpriced,
            kept=unsized | stays,
            expected_gain=expected_gain,
            round_trip_cost=round_trip_cost,
            sectors=sectors,
            budget=budget,
            risk=risk,
            config=config,
            note=note,
            warnings=warnings,
        )
    if limited:
        warnings.append("turnover_limited")

    final = _limit(
        desired,
        sectors=sectors,
        budget=budget,
        risk=risk,
        config=config,
        protected=tax_held,
        held=current,
        unpriced=unpriced,
        unsized=unsized,
    )
    if not defensive:  # there every sell is wanted
        _skip_dust_sells(
            final,
            current,
            desired=desired,
            hard_exits=hard_exits,
            sectors=sectors,
            budget=budget,
            risk=risk,
            config=config,
        )
    for symbol in (s for s, w in desired.items() if final.get(s, 0.0) < w - _DUST):
        note(symbol, "limit_cut")
    final = {s: w for s, w in final.items() if w > _DUST}
    warnings.extend(_book_warnings(symbols, final, sectors, config))
    return _result(final, current, _volatility(final, *risk, safe), reasons, warnings)


def _sleeve_target(
    candidates: Mapping[str, float],
    vols: Mapping[str, float],
    held: Mapping[str, Holding],
    *,
    trade_date: date,
    hard_exits: frozenset[str],
    unpriced: frozenset[str],
    kept: frozenset[str],
    expected_gain: Mapping[str, float] | None,
    round_trip_cost: float | Mapping[str, float] | None,
    sectors: Mapping[str, str | None],
    budget: float,
    risk: tuple[list[str], Matrix],
    config: PortfolioConfig,
    note: Callable[[str, str], None],
    warnings: list[str],
) -> tuple[dict[str, float], frozenset[str], bool]:
    """The signals' target after the trading rules and the turnover limit. `unpriced` and `kept`
    names stay.
    Returns the target, the tax-held names and whether the turnover limit bound."""
    current = {s: h.weight for s, h in held.items() if h.weight > 0}
    if len(candidates) < config.min_holdings:  # no view: keep the book
        warnings.append("too_few_candidates")
        desired = dict(current)
    else:
        desired = _signal_target(
            candidates, vols, sectors=sectors, budget=budget, risk=risk, config=config
        )
        for symbol in desired:
            note(symbol, "signal")
        desired.update({s: current[s] for s in unpriced | kept})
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
    if _make_affordable(
        desired,
        current,
        hard_exits=hard_exits,
        sectors=sectors,
        budget=budget,
        risk=risk,
        config=config,
        note=note,
    ):
        warnings.append("sells_held_by_volatility")
    limited = _limit_turnover(desired, current, hard_exits, config.max_turnover)
    return desired, tax_held, limited


def _defensive_target(
    current: Mapping[str, float],
    *,
    hard_exits: frozenset[str],
    unpriced: frozenset[str],
    safe_fresh: bool,
    safe_buyable: bool,
    budget: float,
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> tuple[dict[str, float], bool]:
    """Stocks to 0 and `safe_etf` to `budget`, within the turnover limit: hard exits, then stock
    sells, then the safe ETF, bought only if `safe_buyable`. `unpriced` names stay. Returns the
    target and whether the limit bound."""
    safe = config.safe_etf
    fixed = {s: w for s, w in current.items() if s in unpriced}
    stocks = {
        s: w for s, w in current.items() if s != safe and s not in hard_exits and s not in unpriced
    }
    for symbol in sorted(set(current) & hard_exits):
        note(symbol, "hard_exit")
    room = max(config.max_turnover - sum(current.get(s, 0.0) for s in hard_exits), 0.0)
    selling = sum(stocks.values())
    sold = min(selling, room)
    left = 0.0 if selling <= room + _DUST else 1 - sold / selling
    desired = {**fixed, **{s: w * left for s, w in stocks.items()}}
    for symbol in stocks:
        note(symbol, "defensive")
    limited = selling > room + _DUST
    if safe not in hard_exits:
        now = current.get(safe, 0.0)
        target = now
        if safe_fresh:
            asked = budget - sum(w for s, w in desired.items() if s != safe) - now
            if not safe_buyable:  # not bought; over the budget it is still sold here
                asked = min(asked, 0.0)
            spare = room - sold
            limited = limited or abs(asked) > spare + _DUST
            target = now + max(min(asked, spare), -spare)
            note(safe, "defensive")
        desired[safe] = target
    return desired, limited


def _position_rules(
    desired: dict[str, float],
    held: Mapping[str, Holding],
    hard_exits: frozenset[str],
    trade_date: date,
    *,
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> frozenset[str]:
    """Tax-aware hold, no averaging down and hard exits, in place. Returns the tax-held names.
    `safe_etf` is exempt from the first two."""
    tax_held = set()
    for symbol, position in held.items():
        now = position.weight
        if now <= 0 or symbol in hard_exits or symbol == config.safe_etf:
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
    round_trip_cost: float | Mapping[str, float] | None,
    config: PortfolioConfig,
    note: Callable[[str, str], None],
) -> None:
    """Undo, in place, trades that are not worth their cost. A new name needed to reach
    `min_holdings` is bought anyway."""
    gains = expected_gain or {}
    held_after = sum(1 for s, w in desired.items() if w > _EPS and s != config.safe_etf)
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
            assert round_trip_cost is not None  # checked by _check_estimates
            cost = (
                round_trip_cost[symbol] if isinstance(round_trip_cost, Mapping) else round_trip_cost
            )
            skip = gain < cost
        if not skip:
            continue
        if now == 0:
            if symbol != config.safe_etf:
                if held_after <= config.min_holdings:
                    continue
                held_after -= 1
            desired.pop(symbol)
        else:
            if target == 0 and symbol != config.safe_etf:
                held_after += 1
            desired[symbol] = now
        note(symbol, "no_trade_band")
