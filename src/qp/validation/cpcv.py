"""PROTECTED. Combinatorial purged cross-validation and the probability of backtest overfitting.

CPCV (López de Prado, "Advances in Financial Machine Learning", 2018, ch. 7 and 12): the rows, in
time order, are cut into contiguous groups; every choice of `test_groups` of them is a test set.
A training row is dropped (purged) if the span its label reads overlaps a span a test label reads,
and (embargo) if it falls within `embargo` rows after one.

PBO (Bailey, Borwein, López de Prado and Zhu, "The probability of backtest overfitting", Journal of
Computational Finance 20(4), 2017), by combinatorially symmetric cross-validation: how often the
configuration that is best in sample is at or below the median out of sample.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from itertools import combinations

import numpy as np

_TWO = 2
_MEDIAN = 0.5  # relative rank: at or below it the logit is <= 0


@dataclass(frozen=True)
class Split:
    groups: tuple[int, ...]  # the groups tested
    train: np.ndarray
    test: np.ndarray


@dataclass(frozen=True)
class Overfitting:
    probability: float
    combinations: int
    configurations: int
    blocks: int


def path_count(groups: int, test_groups: int) -> int:
    return math.comb(groups, test_groups) * test_groups // groups


def purged_splits(
    n: int,
    groups: int,
    test_groups: int,
    *,
    label_end: np.ndarray | None = None,
    embargo: int = 0,
) -> list[Split]:
    """`label_end[i]`: the last row the label of row i reads (default: row i alone)."""
    if not (_TWO <= groups <= n and 1 <= test_groups < groups) or embargo < 0:
        raise ValueError(f"{n} rows cannot be split into {groups} groups testing {test_groups}")
    rows = np.arange(n)
    ends = rows if label_end is None else np.asarray(label_end)
    if ends.shape != (n,) or np.any(ends < rows):
        raise ValueError("label_end needs one row per row, none before the row itself")
    blocks = np.array_split(rows, groups)
    out = []
    for chosen in combinations(range(groups), test_groups):
        keep = np.ones(n, dtype=bool)
        for group in chosen:
            first, last = int(blocks[group][0]), int(blocks[group][-1])
            reach = int(ends[first : last + 1].max())  # the furthest a test label reads
            keep &= ~((rows <= reach) & (ends >= first))
            keep &= ~((rows > reach) & (rows <= reach + embargo))
        test = np.concatenate([blocks[g] for g in chosen])
        out.append(Split(chosen, rows[keep], test))
    return out


def cross_validate(
    fit_predict: Callable[[np.ndarray, np.ndarray], np.ndarray],
    n: int,
    groups: int,
    test_groups: int,
    *,
    label_end: np.ndarray | None = None,
    embargo: int = 0,
) -> np.ndarray:
    """Backtest paths, shape (paths, n): `fit_predict(train rows, test rows)` returns one value per
    test row, and each path takes every row once, from a model that did not train on it."""
    paths = np.full((path_count(groups, test_groups), n), np.nan)
    blocks = np.array_split(np.arange(n), groups)
    used = [0] * groups
    for split in purged_splits(n, groups, test_groups, label_end=label_end, embargo=embargo):
        predicted = np.asarray(fit_predict(split.train, split.test), dtype=np.float64)
        if predicted.shape != split.test.shape:
            raise ValueError("fit_predict must return one value per test row")
        start = 0
        for group in split.groups:
            size = len(blocks[group])
            paths[used[group], blocks[group]] = predicted[start : start + size]
            used[group] += 1
            start += size
    return paths


def pbo(returns: np.ndarray, *, blocks: int = 16) -> Overfitting:
    """`returns`: (periods, configurations), one column per configuration tried. The oldest
    periods that do not fill a block are dropped. Performance is the Sharpe ratio."""
    values = np.asarray(returns, dtype=np.float64)
    if values.ndim != _TWO or values.shape[1] < _TWO or not np.all(np.isfinite(values)):
        raise ValueError("PBO needs two or more configurations of finite returns")
    if blocks < _TWO or blocks % _TWO or values.shape[0] < blocks * _TWO:
        raise ValueError("PBO needs an even number of blocks, each of two periods or more")
    size = values.shape[0] // blocks
    cut = values[values.shape[0] - size * blocks :].reshape(blocks, size, values.shape[1])
    sums, squares = cut.sum(axis=1), (cut**2).sum(axis=1)
    halves = list(combinations(range(blocks), blocks // _TWO))
    chosen = np.zeros((len(halves), blocks))
    for row, half in enumerate(halves):
        chosen[row, list(half)] = 1
    count = size * blocks // _TWO

    def sharpe(mask: np.ndarray) -> np.ndarray:  # one row per half, one column per config
        total = mask @ sums
        spread = np.sqrt(np.maximum((mask @ squares - total**2 / count) / (count - 1), 0))
        out: np.ndarray = np.zeros_like(total)
        np.divide(total / count, spread, out=out, where=spread > 0)
        return out

    inside, outside = sharpe(chosen), sharpe(1 - chosen)
    best = inside.argmax(axis=1)
    picked = outside[np.arange(len(halves)), best][:, None]
    # rank 1 is the worst; equals share their average rank
    rank = (outside < picked).sum(axis=1) + ((outside == picked).sum(axis=1) + 1) / _TWO
    relative = rank / (values.shape[1] + 1)
    return Overfitting(
        probability=float(np.mean(relative <= _MEDIAN)),
        combinations=len(halves),
        configurations=values.shape[1],
        blocks=blocks,
    )
