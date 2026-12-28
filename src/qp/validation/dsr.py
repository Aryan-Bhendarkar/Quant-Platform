"""PROTECTED. Probabilistic and deflated Sharpe ratio (Bailey & López de Prado).

PSR, "The Sharpe ratio efficient frontier", Journal of Risk 15(2), 2012:

    PSR(SR*) = Z[(SR - SR*) sqrt(T - 1) / sqrt(1 - g3 SR + (g4 - 1) / 4 SR^2)]

DSR, "The deflated Sharpe ratio", Journal of Portfolio Management 40(5), 2014: PSR at the Sharpe
ratio the best of N trials with no skill would be expected to show,

    SR0 = sqrt(V) ((1 - c) Z^-1(1 - 1/N) + c Z^-1(1 - 1/(N e)))

where V is the variance of the trials' Sharpe ratios and c the Euler-Mascheroni constant. SR, SR0
and V are per period (not annualised); g4 is the kurtosis, 3 for a normal. N is every trial: no
clustering into "independent" ones, which would only lower it.

House rule, not in the paper (ADR 0025): V is floored at the variance of one Sharpe estimate. Both
variances and both ratios are reported; the gate uses the floored one.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

EULER_GAMMA = 0.5772156649015329
PERIODS = 252
_NORMAL = NormalDist()
_FEWEST = 3


@dataclass(frozen=True)
class Moments:
    sharpe: float  # per period
    observations: int
    skew: float
    kurtosis: float


@dataclass(frozen=True)
class Deflated:
    dsr: float
    trials: int
    sharpe: float  # per period, as are the next two
    benchmark_sharpe: float  # SR0
    variance: float  # the one used: the larger of the two below
    cross_trial_variance: float | None  # the paper's V; None with fewer than two trial ratios
    floor_variance: float  # of one Sharpe estimate (house rule)
    dsr_cross_trial_only: float | None  # DSR at the paper's V, for comparison
    observations: int
    skew: float
    kurtosis: float


def moments(returns: Sequence[float] | np.ndarray) -> Moments:
    values = np.asarray(returns, dtype=np.float64)
    if len(values) < _FEWEST or not np.all(np.isfinite(values)):
        raise ValueError(f"returns: {_FEWEST} or more finite values are needed")
    spread = float(values.std(ddof=1))
    centred = values - values.mean()
    second = float(np.mean(centred**2))
    if not spread > 1e-12 * max(1.0, abs(float(values.mean()))):
        raise ValueError("returns: a flat series has no Sharpe ratio")
    return Moments(
        sharpe=float(values.mean()) / spread,
        observations=len(values),
        skew=float(np.mean(centred**3)) / second**1.5,
        kurtosis=float(np.mean(centred**4)) / second**2,
    )


def _sharpe_variance(sharpe: float, skew: float, kurtosis: float) -> float:
    """The numerator of the variance of a Sharpe estimate (times T - 1)."""
    value = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
    if value <= 0:
        raise ValueError("returns: these moments give no variance for the Sharpe ratio")
    return value


def probabilistic_sharpe(
    sharpe: float, benchmark: float, observations: int, skew: float, kurtosis: float
) -> float:
    """The probability that the true Sharpe ratio is above `benchmark`. All per period."""
    spread = math.sqrt(_sharpe_variance(sharpe, skew, kurtosis))
    return _NORMAL.cdf((sharpe - benchmark) * math.sqrt(observations - 1) / spread)


def expected_max_sharpe(variance: float, trials: int) -> float:
    """SR0. With one trial there was no selection, so nothing to deflate."""
    if trials <= 1:
        return 0.0
    return math.sqrt(variance) * (
        (1 - EULER_GAMMA) * _NORMAL.inv_cdf(1 - 1 / trials)
        + EULER_GAMMA * _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
    )


def deflated_sharpe(
    returns: Sequence[float] | np.ndarray, *, trials: int, trial_sharpes: Sequence[float]
) -> Deflated:
    """DSR of `returns` chosen from `trials` attempts. `trial_sharpes` are annualised.

    V is never taken below the variance of one Sharpe estimate from this many returns: the
    perturbation runs are near copies of each other, and their spread alone would make V, and with
    it the deflation, almost nothing.
    """
    own = moments(returns)
    floor = _sharpe_variance(own.sharpe, own.skew, own.kurtosis) / (own.observations - 1)
    known = np.asarray(trial_sharpes, dtype=np.float64) / math.sqrt(PERIODS)
    known = known[np.isfinite(known)]
    cross = float(known.var(ddof=1)) if len(known) > 1 else None
    variance = floor if cross is None else max(floor, cross)
    benchmark = expected_max_sharpe(variance, trials)

    def against(level: float) -> float:
        return probabilistic_sharpe(own.sharpe, level, own.observations, own.skew, own.kurtosis)

    return Deflated(
        dsr=against(benchmark),
        cross_trial_variance=cross,
        floor_variance=floor,
        dsr_cross_trial_only=None if cross is None else against(expected_max_sharpe(cross, trials)),
        trials=trials,
        sharpe=own.sharpe,
        benchmark_sharpe=benchmark,
        variance=variance,
        observations=own.observations,
        skew=own.skew,
        kurtosis=own.kurtosis,
    )
