"""P1-04: combinatorial purged cross-validation and the probability of backtest overfitting.

Split and path counts: López de Prado (2018), "Advances in Financial Machine Learning", ch. 12:
6 groups with 2 tested give 15 splits and 5 paths. PBO: Bailey, Borwein, López de Prado and Zhu
(2017), "The probability of backtest overfitting", Journal of Computational Finance 20(4). The PBO
expectations here are derived by hand from the constructed matrices, not taken from the paper.
"""

from __future__ import annotations

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.validation import cpcv


def test_six_groups_two_tested_give_fifteen_splits_and_five_paths() -> None:
    splits = cpcv.purged_splits(60, 6, 2)
    assert len(splits) == 15
    assert cpcv.path_count(6, 2) == 5
    for group in range(6):
        assert sum(group in s.groups for s in splits) == 5


@pytest.mark.leakage
@settings(deadline=None)
@given(
    st.integers(20, 90),
    st.integers(3, 6),
    st.integers(1, 2),
    st.integers(0, 8),
    st.integers(0, 6),
)
def test_no_training_label_overlaps_a_test_label_or_the_embargo(
    n: int, groups: int, tested: int, horizon: int, embargo: int
) -> None:
    label_end = np.minimum(np.arange(n) + horizon, n - 1)
    for split in cpcv.purged_splits(n, groups, tested, label_end=label_end, embargo=embargo):
        test = set(split.test.tolist())
        assert not test & set(split.train.tolist())
        read_by_test = {k for j in test for k in range(j, int(label_end[j]) + 1)}
        for i in split.train.tolist():
            assert not read_by_test & set(range(i, int(label_end[i]) + 1))
            after = [j for j in read_by_test if j < i]
            assert not after or i - max(after) > embargo


@pytest.mark.leakage
def test_a_model_that_memorises_labels_learns_nothing_about_the_test_rows() -> None:
    n, horizon = 120, 5
    label_end = np.minimum(np.arange(n) + horizon, n - 1)

    def peek(train: np.ndarray, test: np.ndarray) -> np.ndarray:
        seen = {k for i in train for k in range(i, int(label_end[i]) + 1)}
        return np.array([float(any(k in seen for k in range(j, label_end[j] + 1))) for j in test])

    paths = cpcv.cross_validate(peek, n, 6, 2, label_end=label_end, embargo=2)
    assert paths.shape == (5, n)
    assert not paths.any()


def test_every_path_predicts_every_row_once() -> None:
    paths = cpcv.cross_validate(lambda _train, test: test.astype(float), 60, 6, 2)
    assert paths.shape == (5, 60)
    for path in paths:
        assert path.tolist() == list(range(60))


@pytest.mark.parametrize(
    "arguments",
    [
        {"groups": 1, "test_groups": 1},
        {"groups": 4, "test_groups": 4},
        {"groups": 99, "test_groups": 1},
    ],
)
def test_impossible_splits_are_refused(arguments: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="group"):
        cpcv.purged_splits(10, **arguments)


def test_a_label_that_ends_before_it_starts_is_refused() -> None:
    with pytest.raises(ValueError, match="label_end"):
        cpcv.purged_splits(10, 2, 1, label_end=np.zeros(10, dtype=int))


def _noise(columns: int, rows: int = 320) -> np.ndarray:
    return np.random.default_rng(5).normal(0, 0.01, (rows, columns))


def test_pbo_is_zero_when_one_configuration_is_better_everywhere() -> None:
    returns = _noise(4) * 0.01
    returns[:, 2] += 0.01
    found = cpcv.pbo(returns, blocks=8)
    assert found.probability == 0.0
    assert found.combinations == 70  # C(8, 4)


def test_pbo_is_one_when_the_best_in_sample_is_always_worst_out_of_sample() -> None:
    """Two configurations, two blocks, each winning one of them: by hand, both ways round the
    winner in sample loses out of sample."""
    wiggle = np.tile([0.001, -0.001], 40)
    first = np.concatenate([wiggle + 0.01, wiggle - 0.01])
    second = np.concatenate([wiggle - 0.01, wiggle + 0.01])
    found = cpcv.pbo(np.column_stack([first, second]), blocks=2)
    assert found.combinations == 2
    assert found.probability == 1.0


def test_pbo_needs_a_choice_to_be_made() -> None:
    with pytest.raises(ValueError, match="two"):
        cpcv.pbo(_noise(1))
    with pytest.raises(ValueError, match="even"):
        cpcv.pbo(_noise(3), blocks=5)
