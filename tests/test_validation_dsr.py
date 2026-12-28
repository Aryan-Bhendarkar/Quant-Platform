"""P1-04: probabilistic and deflated Sharpe ratio against worked numbers.

Sources. The numbers are those of the numerical examples of
[1] Bailey, D. H. and López de Prado, M. (2012), "The Sharpe ratio efficient frontier", Journal of
    Risk 15(2): a monthly record with Sharpe 0.458, skew -2.448, kurtosis 10.164 over 24 months has
    PSR(0) = 0.913, against 0.982 if the returns were normal.
[2] Bailey, D. H. and López de Prado, M. (2014), "The deflated Sharpe ratio", Journal of Portfolio
    Management 40(5): annualised Sharpe 2.5 over 1250 daily returns, skew -3, kurtosis 10, chosen
    from N = 100 trials with variance 1/2 (annualised) gives SR0 = 0.1132 a day and DSR = 0.9004;
    with N = 46 the DSR would be 0.9505.
The papers could not be fetched (no network): the values are recalled, and each was reproduced from
the published formulas independently of the code under test before being written here.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from qp.validation import dsr

DAILY = math.sqrt(250)  # the paper's year


def test_psr_matches_the_efficient_frontier_example() -> None:
    assert dsr.probabilistic_sharpe(0.458, 0.0, 24, -2.448, 10.164) == pytest.approx(
        0.913, abs=5e-4
    )
    assert dsr.probabilistic_sharpe(0.458, 0.0, 24, 0.0, 3.0) == pytest.approx(0.982, abs=5e-4)


def test_expected_maximum_sharpe_matches_the_dsr_example() -> None:
    assert dsr.expected_max_sharpe(0.5 / 250, 100) == pytest.approx(0.1132, abs=5e-5)


@pytest.mark.parametrize(("trials", "expected"), [(100, 0.9004), (46, 0.9505)])
def test_dsr_matches_the_dsr_example(trials: int, expected: float) -> None:
    benchmark = dsr.expected_max_sharpe(0.5 / 250, trials)
    got = dsr.probabilistic_sharpe(2.5 / DAILY, benchmark, 1250, -3.0, 10.0)
    assert got == pytest.approx(expected, abs=5e-5)


def test_one_trial_has_nothing_to_deflate() -> None:
    assert dsr.expected_max_sharpe(0.01, 1) == 0.0


def test_moments_are_population_moments_and_raw_kurtosis() -> None:
    # by hand: values -1, 0, 0, 1 have mean 0, m2 = 0.5, m3 = 0, m4 = 0.5
    found = dsr.moments([-1.0, 0.0, 0.0, 1.0])
    assert found.observations == 4
    assert found.skew == pytest.approx(0.0)
    assert found.kurtosis == pytest.approx(0.5 / 0.25)
    assert found.sharpe == 0.0


@pytest.mark.parametrize("returns", [[0.01, 0.02], [0.01] * 10, [0.0, math.nan, 0.1]])
def test_a_series_without_moments_is_refused(returns: list[float]) -> None:
    with pytest.raises(ValueError, match="returns"):
        dsr.moments(returns)


def _series() -> np.ndarray:
    return np.random.default_rng(0).normal(0.0008, 0.01, 1000)


@given(st.integers(1, 2000), st.integers(1, 2000))
def test_more_trials_never_raise_the_dsr(first: int, more: int) -> None:
    sharpes = [0.3, 0.5, 0.9]
    low = dsr.deflated_sharpe(_series(), trials=first, trial_sharpes=sharpes)
    high = dsr.deflated_sharpe(_series(), trials=first + more, trial_sharpes=sharpes)
    assert high.dsr <= low.dsr + 1e-12


def test_near_identical_trials_cannot_make_the_variance_vanish() -> None:
    """Perturbation runs are alike: the variance is floored at the estimator's own."""
    result = dsr.deflated_sharpe(_series(), trials=50, trial_sharpes=[0.5, 0.5, 0.5])
    own = dsr.moments(_series())
    floor = (1 - own.skew * own.sharpe + (own.kurtosis - 1) / 4 * own.sharpe**2) / 999
    assert result.variance == pytest.approx(floor)
    wide = dsr.deflated_sharpe(_series(), trials=50, trial_sharpes=[-3.0, 0.0, 3.0])
    assert wide.variance == pytest.approx(9.0 / 252)  # annualised in, per period inside
    assert wide.dsr < result.dsr


def test_both_variances_and_both_dsrs_are_reported() -> None:
    """The floor is a house rule: the reader also gets the paper's number."""
    result = dsr.deflated_sharpe(_series(), trials=50, trial_sharpes=[0.4, 0.5, 0.6])
    assert result.cross_trial_variance == pytest.approx(0.01 / 252)
    assert result.floor_variance > result.cross_trial_variance
    assert result.variance == result.floor_variance
    paper = dsr.probabilistic_sharpe(
        result.sharpe,
        dsr.expected_max_sharpe(0.01 / 252, 50),
        result.observations,
        result.skew,
        result.kurtosis,
    )
    assert result.dsr_cross_trial_only == pytest.approx(paper)
    assert result.dsr_cross_trial_only > result.dsr


def test_one_trial_sharpe_has_no_cross_trial_figure() -> None:
    result = dsr.deflated_sharpe(_series(), trials=1, trial_sharpes=[0.5])
    assert result.cross_trial_variance is None and result.dsr_cross_trial_only is None
