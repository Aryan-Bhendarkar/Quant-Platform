"""What a holding with no usable price today is worth (rules rewrite, fix 11).

One rule for paper, backtest and the gate. Unknown cause: the last price less 35%, then nothing
after 21 sessions. A known merger or demerger, or a traded close that is not verified: the last
usable price. With more than one unknown-cause name, or over 20% of the book in them, the cut marks
are not trusted: use last prices and stop buys. The drawdown ladder then judges the book at those
last prices, the kindest they could be, so a fall it still shows is real. A name already marked at
nothing is settled and no longer counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

UNKNOWN_CUT = Decimal("0.35")
ZERO_AFTER_SESSIONS = 21
STRESS_SHARE = Decimal("0.2")
# trading sessions in a row with a held close still unchecked, after which nothing is bought or
# sold until it is checked (owner decision 2026-12-31). No halt: a drawdown or manual halt still
# sells, and the disaster stops stay.
UNCHECKED_LIMIT = 5

UNKNOWN, MERGED, UNVERIFIED = "unknown", "merged", "unverified"


@dataclass(frozen=True)
class Stuck:
    quantity: int
    last: Decimal  # the last usable price
    cause: str  # `UNKNOWN`, `MERGED` or `UNVERIFIED`
    sessions: int  # sessions in a row without a bar


def mark_price(stuck: Stuck) -> Decimal:
    if stuck.cause != UNKNOWN:
        return stuck.last
    if stuck.sessions > ZERO_AFTER_SESSIONS:
        return Decimal(0)
    return stuck.last * (1 - UNKNOWN_CUT)


def equity_price(stuck: Stuck, *, bad: bool) -> Decimal:
    """What equity counts: under stress the last price, unless the name is already at nothing."""
    mark = mark_price(stuck)
    return stuck.last if bad and mark else mark


def stressed(stuck: Mapping[str, Stuck], *, equity: Decimal) -> bool:
    """Whether the marks are not to be trusted. `equity` counts every name at its last price."""
    unknown = [
        s for s in stuck.values() if s.cause == UNKNOWN and s.sessions <= ZERO_AFTER_SESSIONS
    ]
    value = sum((s.last * s.quantity for s in unknown), Decimal(0))
    return len(unknown) > 1 or value > STRESS_SHARE * equity
