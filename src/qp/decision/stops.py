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


def average_true_range(bars: pl.DataFrame, days: int = ATR_DAYS) -> float | None:
    """Simple mean of the last `days` true ranges. Columns: date, high, low, close.

    The caller passes only completed sessions. Fewer than `days` true ranges gives None.
    """
    previous = pl.col("close").shift(1)
    ranges = (
        bars.sort("date")
        .select(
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
    if not (math.isfinite(entry_price) and entry_price > 0):
        raise ValueError(f"entry_price must be positive, got {entry_price!r}")
    if not (math.isfinite(atr) and atr >= 0):
        raise ValueError(f"atr must be zero or more, got {atr!r}")
    distance = min(max(atr_multiple * atr / entry_price, min_distance), max_distance)
    return entry_price * (1 - distance)


def stop_fill_price(day_open: float, day_low: float, stop: float) -> float | None:
    """The simulated fill on a session: None if not hit, else the stop, or the open on a gap."""
    if day_low > stop:
        return None
    return min(day_open, stop)
