"""The disaster stop (ADR 0007), as pure functions so backtest, paper and the broker GTT agree.

3 x ATR(20) below the entry price, distance clamped to 12-25%. Entry price and bars must be in the
same price basis (after a split or bonus, adjust both). The defaults mirror
`config/risk_limits.yaml: disaster_stop` (a test holds them equal). The price is not rounded to
the exchange tick: the order side does that.
"""

from __future__ import annotations

import math

import polars as pl

ATR_DAYS = 20
ATR_MULTIPLE = 3.0
MIN_DISTANCE = 0.12
MAX_DISTANCE = 0.25


def _positive(name: str, value: float | None) -> float:
    if value is None or not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be positive, got {value!r}")
    return value


def average_true_range(bars: pl.DataFrame, days: int = ATR_DAYS) -> float | None:
    """Simple mean of the last `days` true ranges. Columns: date, high, low, close.

    The caller passes only completed sessions. Fewer than `days` true ranges gives None. A bad bar
    among those used raises: a wrong stop is worse than none being computed.
    """
    bars = bars.sort("date").tail(days + 1)
    prices = [pl.col(c) for c in ("high", "low", "close")]
    good = pl.all_horizontal(
        *(p.is_finite() & (p > 0) for p in prices), pl.col("high") >= pl.col("low")
    )
    bad = bars.filter(~good.fill_null(False))
    if not bad.is_empty():
        raise ValueError(f"bad price in the bars of {bad['date'].to_list()}")
    if bars["date"].null_count() or bars["date"].is_duplicated().any():
        raise ValueError("bars need one row per date")
    previous = pl.col("close").shift(1)
    ranges = (
        bars.select(
            pl.when(previous.is_not_null()).then(
                pl.max_horizontal(
                    pl.col("high") - pl.col("low"),
                    (pl.col("high") - previous).abs(),
                    (pl.col("low") - previous).abs(),
                )
            )
        )
        .to_series()
        .drop_nulls()
    )
    if ranges.len() < days:
        return None
    return float(ranges.tail(days).to_numpy().mean())


def disaster_stop_price(
    entry_price: float,
    atr: float,
    *,
    atr_multiple: float = ATR_MULTIPLE,
    min_distance: float = MIN_DISTANCE,
    max_distance: float = MAX_DISTANCE,
) -> float:
    """The stop trigger for a position entered at `entry_price`."""
    _positive("entry_price", entry_price)
    _positive("atr_multiple", atr_multiple)
    if not 0 < min_distance <= max_distance < 1:
        raise ValueError(f"need 0 < min <= max < 1, got {min_distance!r} and {max_distance!r}")
    if not (math.isfinite(atr) and atr >= 0):
        raise ValueError(f"atr must be zero or more, got {atr!r}")
    distance = min(max(atr_multiple * atr / entry_price, min_distance), max_distance)
    return entry_price * (1 - distance)


def stop_fill_price(day_open: float, day_low: float, stop: float) -> float | None:
    """The simulated fill on a session: None if not hit, else the stop, or the open on a gap.

    A bad bar or stop raises: it must be neither a false hit nor a silent miss.
    """
    _positive("day_open", day_open)
    _positive("day_low", day_low)
    _positive("stop", stop)
    if day_low > day_open:
        raise ValueError(f"day_low {day_low!r} is above day_open {day_open!r}")
    if day_low > stop:
        return None
    return min(day_open, stop)
