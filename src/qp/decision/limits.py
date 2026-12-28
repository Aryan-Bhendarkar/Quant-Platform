"""The next-open limit order, as pure functions so paper and backtest can fill it the same way.

A limit is the edge of the price band around the decision close. It fills at the open if the open
is inside it, else at the limit if the day's range reaches it, else it expires. On a split or bonus
day the limit is put in the new shares (divided by new shares per old one) first.
"""

from __future__ import annotations

from decimal import Decimal


def band_limit(close: Decimal, band: Decimal, *, buying: bool) -> Decimal:
    """Not rounded to the exchange tick: the order side of a live adapter does that."""
    return close * (1 + band if buying else 1 - band)


def limit_fill(
    level: float, low: float, high: float, limit: float, *, buying: bool
) -> float | None:
    """The price before slippage. `level` is the open."""
    if (level <= limit) if buying else (level >= limit):
        return level
    if (low <= limit) if buying else (high >= limit):
        return limit
    return None
