"""Target weights for a sleeve that holds one ETF at a time (the index trend filter).

`qp.decision.portfolio.construct` cannot express this: its 10% position cap and 15-name minimum are
for a basket of shares, and it says not to feed it the trend filter's rows. The same turnover limit
applies (sells first, as in construct's defensive mode), so a full switch takes several sessions:
call it every session until `current` reaches the target. A pure function: the same call serves
backtest, paper and live (CLAUDE.md rule 10).
"""

from __future__ import annotations

from collections.abc import Mapping

_DUST = 1e-9


def switch_target(
    current: Mapping[str, float],
    chosen: str,
    *,
    max_turnover: float,
    budget: float = 1.0,
    min_resize: float = 0.005,
) -> dict[str, float]:
    """The weights to hold after one session of moving `current` (symbol to fraction) into
    `chosen`. Never negative, and it never buys past `budget`: no leverage, no short. An oversized
    `chosen` is trimmed once the other ETFs are sold."""
    others = {s: w for s, w in current.items() if s != chosen and w > _DUST}
    now = current.get(chosen, 0.0)
    if not others and now > 0 and abs(now - budget) <= min_resize:
        return {chosen: now}
    if not others and now > budget:  # the budget shrank: sell down to it
        return {chosen: max(budget, now - max_turnover)}
    selling = sum(others.values())
    sold = min(selling, max_turnover)
    left = 0.0 if selling <= max_turnover + _DUST else 1 - sold / selling
    out = {s: w * left for s, w in others.items() if w * left > _DUST}
    bought = max(min(budget - now - sum(out.values()), max_turnover - sold), 0.0)
    if now + bought > _DUST:
        out[chosen] = now + bought
    return out


def reached(
    weights: Mapping[str, float], chosen: str, *, budget: float = 1.0, min_resize: float = 0.005
) -> bool:
    """Whether nothing more has to be traded to hold `budget` of `chosen`."""
    others = sum(w for s, w in weights.items() if s != chosen)
    return others <= _DUST and abs(weights.get(chosen, 0.0) - budget) <= min_resize
