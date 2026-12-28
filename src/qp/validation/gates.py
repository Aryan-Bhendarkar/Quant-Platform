"""PROTECTED. Metrics and the backtest gate of `config/validation.yaml` (spec section 15).

A rule that cannot be evaluated is FAIL with the reason. A pass on a run priced mostly from assumed
rates is `PASS_ASSUMED`, not a plain pass (ADR 0019). Sharpe ratios use a risk-free rate of zero
for the strategy and the benchmark alike: no risk-free series is held.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import numpy as np

PASS = "PASS"  # noqa: S105
PASS_ASSUMED = "PASS (mostly assumed rates)"  # noqa: S105
FAIL = "FAIL"
MOSTLY = 0.5
QUALIFIED = 3  # exit code of a pass that rests mostly on assumed rates
_TWO = 2  # the fewest points that make a curve


@dataclass
class Gate:
    name: str
    status: str
    detail: str
    rate_dependent: bool = False
    stressed: str | None = None  # the same rule at 0.50% brokerage before 2019-10-01


@dataclass(frozen=True)
class Metrics:
    start: date
    end: date
    total_return: float
    cagr: float
    sharpe: float
    max_drawdown: float  # a positive fraction of the peak
    volatility: float


def metrics(curve: Sequence[tuple[date, float]]) -> Metrics:
    values = np.array([v for _, v in curve], dtype=np.float64)
    if len(values) < _TWO or not np.all(np.isfinite(values) & (values > 0)):
        raise ValueError("an equity curve needs two or more positive values")
    returns = values[1:] / values[:-1] - 1
    spread = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    start, end = curve[0][0], curve[-1][0]
    years = (end - start).days / 365.25
    total = float(values[-1] / values[0] - 1)
    return Metrics(
        start=start,
        end=end,
        total_return=total,
        cagr=(1 + total) ** (1 / years) - 1 if years > 0 else 0.0,
        sharpe=float(returns.mean()) / spread * math.sqrt(252) if spread > 0 else 0.0,
        max_drawdown=float(np.max(1 - values / np.maximum.accumulate(values))),
        volatility=spread * math.sqrt(252),
    )


def qualify(status: str, *, assumed_share: float) -> str:
    return PASS_ASSUMED if status == PASS and assumed_share > MOSTLY else status


def check(name: str, ok: bool, detail: str, *, rate_dependent: bool = False) -> Gate:
    return Gate(name, PASS if ok else FAIL, detail, rate_dependent)


def tax_complete(untaxed_by_year: Mapping[str, Decimal], *, include_tax: bool) -> Gate:
    """Judged a financial year at a time: a later loss does not undo tax an earlier gain owed."""
    gains = {year: gain for year, gain in sorted(untaxed_by_year.items()) if gain > 0}
    detail = (
        "untaxed gains in funds whose tax is not modelled: "
        + ", ".join(f"Rs {gain:.2f} in {year}" for year, gain in gains.items())
        if gains
        else "no year has a gain in a fund whose tax is not modelled"
    )
    if not include_tax:
        detail = "costs.include_tax is off"
    return check("tax_complete", include_tax and not gains, detail)


def exit_code(gates: Sequence[Gate]) -> int:
    """0 only if every gate is a plain pass; 3 if the only reservation is assumed rates (2 is the
    command line's usage error)."""
    if not gates or any(g.status == FAIL for g in gates):
        return 1
    return QUALIFIED if any(g.status != PASS for g in gates) else 0
