"""The build plan (rules rewrite, fix 2), one rule for backtest, paper and live.

Each rebalance, first build or restart writes the quantity to hold of every name, valid for
`PLAN_SESSIONS` sessions and worked every one of them: money from a sale is not there to buy with
until the sale has filled. A name sold by a stop or a forced exit leaves the plan, so it is not
bought back before the next rebalance. A halt drops the plan; a new rebalance replaces it. What is
unfilled at the end lapses.

The 25% daily turnover limit is waived for a first build, for a restart after the book was sold,
and while a basket holds fewer names than its minimum.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

PLAN_SESSIONS = 5
REBALANCE, FIRST_BUILD, RESTART = "rebalance", "first_build", "restart"
KINDS = (REBALANCE, FIRST_BUILD, RESTART)


@dataclass(frozen=True)
class BuildPlan:
    targets: Mapping[str, int]  # shares to hold; 0 sells the name out
    kind: str = REBALANCE
    sessions_left: int = PLAN_SESSIONS

    def orders(self, held: Mapping[str, int]) -> list[tuple[str, int]]:
        """(symbol, signed quantity) still to trade, sells first."""
        out = [(s, q - held.get(s, 0)) for s, q in self.targets.items() if q != held.get(s, 0)]
        return sorted(out, key=lambda order: (order[1] > 0, order[0]))

    def unfilled(self, held: Mapping[str, int]) -> dict[str, int]:
        return dict(self.orders(held))

    @property
    def expired(self) -> bool:
        return self.sessions_left <= 0

    def worked(self) -> BuildPlan:
        """The plan after one more session's orders."""
        return replace(self, sessions_left=self.sessions_left - 1)

    def without(self, *symbols: str) -> BuildPlan:
        return replace(self, targets={s: q for s, q in self.targets.items() if s not in symbols})

    def split(self, symbol: str, ratio: Decimal) -> BuildPlan:
        """`ratio` is new shares per old one."""
        if symbol not in self.targets:
            return self
        return replace(self, targets={**self.targets, symbol: int(self.targets[symbol] * ratio)})


def waives_turnover(
    kind: str,
    targets: Mapping[str, int],
    held: Mapping[str, int],
    *,
    etfs: Collection[str],
    min_names: int,
) -> bool:
    if kind in (FIRST_BUILD, RESTART):
        return True
    basket = any(q > 0 and s not in etfs for s, q in targets.items())
    return basket and sum(1 for s, q in held.items() if q > 0 and s not in etfs) < min_names


def limit_sells(
    orders: Sequence[tuple[str, int]],
    prices: Mapping[str, float],
    *,
    equity: float,
    limit: float,
) -> list[tuple[str, int]]:
    """`orders` with the sells scaled down pro rata to `limit` of `equity`. Buys are left to the
    gate, which counts the sells against the same limit. A sell scaled to nothing is dropped."""
    selling = sum(-q * prices.get(s, 0.0) for s, q in orders if q < 0)
    room = max(limit * equity, 0.0)
    if selling <= room:
        return list(orders)
    share = room / selling
    cut = [(s, q if q > 0 else -math.floor(-q * share)) for s, q in orders]
    return [(s, q) for s, q in cut if q]


def rung_sells(
    held: Mapping[str, int],
    prices: Mapping[str, float],
    *,
    equity: float,
    cap: float,
    safe: str,
) -> dict[str, int]:
    """What the -15% rung sells so that shares and risky ETFs are within `cap` of `equity`: the
    same fraction of each, rounded up (rules rewrite, fix 7). A name with no price is left."""
    risky = {s: q for s, q in held.items() if s != safe and q > 0 and prices.get(s, 0) > 0}
    value = sum(q * prices[s] for s, q in risky.items())
    room = max(cap * equity, 0.0)
    if value <= room:
        return {}
    fraction = 1 - room / value
    return {s: min(q, math.ceil(q * fraction - 1e-9)) for s, q in sorted(risky.items())}
