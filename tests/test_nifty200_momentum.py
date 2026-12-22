"""Nifty 200 momentum (P1-06): ranking, skip month, defensive and unknown trend, turnover, leakage.

Synthetic prices only. Each stock is a drift plus an alternating wiggle, so its volatility is a
known non-zero number and the ranking by drift / wiggle is known in advance.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.features.compute import compute_features, known_after
from qp.features.store import AsOfError, FeatureView
from qp.strategies.base import SIGNAL_SCHEMA, Strategy, StrategyConfigError
from qp.strategies.nifty200_momentum import Nifty200Momentum, Turnover, turnover

START = date(2020, 1, 1)
ON, OFF = "NIFTYBEES", "LIQUIDBEES"
DAYS = 320


def _day(i: int) -> date:
    """Consecutive calendar days stand in for sessions: the windows count rows."""
    return START + timedelta(days=i)


def _path(drift: float, wiggle: float = 0.01, days: int = DAYS) -> list[float]:
    steps = drift + wiggle * np.where(np.arange(days) % 2 == 0, 1.0, -1.0)
    return [float(x) for x in 100 * np.exp(np.cumsum(steps))]


def _view(stocks: dict[str, list[float]], index: list[float] | None = None) -> FeatureView:
    """`index` is NIFTYBEES (default: rising, so the trend filter is on)."""
    paths = {ON: _path(0.001) if index is None else index, **stocks}
    frame = pl.DataFrame(
        [
            {"symbol": symbol, "date": _day(i), "adj_close": close, "turnover": 1e6}
            for symbol, closes in paths.items()
            for i, close in enumerate(closes)
        ]
    )
    return FeatureView(compute_features(frame))


def _config(tmp_path: Path, momentum: str = "", top_n: int = 2) -> Path:
    params = momentum or f"lookbacks_months: [6, 12], skip_recent_months: 1, top_n: {top_n}"
    file = tmp_path / "strategies.yaml"
    file.write_text(
        "strategies:\n"
        "  index_trend_filter:\n"
        "    role: [sleeve, gate]\n"
        "    rebalance: weekly\n"
        f"    params: {{ma_days: 200, lookback_months: 12, risk_on_etf: {ON}, "
        f"risk_off_etf: {OFF}}}\n"
        "  nifty200_momentum:\n"
        "    role: [sleeve]\n"
        "    rebalance: monthly\n"
        f"    params: {{{params}}}\n",
        encoding="utf-8",
    )
    return file


DRIFTS = {"AAA": 0.004, "BBB": 0.002, "CCC": 0.0, "DDD": -0.002}
AT = known_after(_day(DAYS - 1))


def _stocks(days: int = DAYS) -> dict[str, list[float]]:
    return {symbol: _path(drift, days=days) for symbol, drift in DRIFTS.items()}


def _symbols(signals: pl.DataFrame) -> list[str]:
    return signals["symbol"].to_list()


def test_parameters_come_from_the_repo_config() -> None:
    strategy: Strategy = Nifty200Momentum()
    assert isinstance(strategy, Nifty200Momentum)
    assert strategy.name == "nifty200_momentum"
    assert strategy.role == {"sleeve"}
    assert strategy.rebalance == "monthly"
    assert (strategy.top_n, strategy.lookbacks, strategy.defensive_symbol) == (25, (6, 12), OFF)


def test_the_top_n_by_momentum_are_chosen_best_first(tmp_path: Path) -> None:
    strategy = Nifty200Momentum(_config(tmp_path))
    signals = strategy.generate(AT, list(DRIFTS), _view(_stocks()))
    assert dict(signals.schema) == SIGNAL_SCHEMA
    assert _symbols(signals) == ["AAA", "BBB"]
    assert signals["score"][0] > signals["score"][1]
    assert signals["confidence"].to_list() == [1.0, 1.0]


def test_volatility_scales_the_return(tmp_path: Path) -> None:
    """The same drift with a quarter of the volatility ranks higher."""
    stocks = {"CALM": _path(0.002, 0.005), "WILD": _path(0.002, 0.02), "FLAT": _path(0.0)}
    strategy = Nifty200Momentum(_config(tmp_path, top_n=1))
    assert _symbols(strategy.generate(AT, list(stocks), _view(stocks))) == ["CALM"]


def test_the_last_month_is_skipped(tmp_path: Path) -> None:
    """A jump inside the last 21 sessions adds no return (it only adds volatility)."""
    jumped = _path(0.0)
    jumped[-10:] = [close * 3 for close in jumped[-10:]]
    stocks = {"JUMP": jumped, "STEADY": _path(0.001)}
    strategy = Nifty200Momentum(_config(tmp_path, top_n=1))
    assert _symbols(strategy.generate(AT, list(stocks), _view(stocks))) == ["STEADY"]


def test_only_the_given_universe_is_ranked_and_never_the_two_etfs(tmp_path: Path) -> None:
    stocks = {**_stocks(), OFF: _path(0.0001, 0.00001)}
    strategy = Nifty200Momentum(_config(tmp_path))
    chosen = strategy.generate(AT, ["CCC", "DDD", ON, OFF, "CCC", "NOPRICES"], _view(stocks))
    assert _symbols(chosen) == ["CCC", "DDD"]


def test_a_stock_without_the_latest_session_or_full_history_is_left_out(tmp_path: Path) -> None:
    stocks = {**_stocks(), "HALTED": _path(0.01, days=DAYS - 1), "NEW": _path(0.01, days=200)}
    strategy = Nifty200Momentum(_config(tmp_path))
    assert _symbols(strategy.generate(AT, list(stocks), _view(stocks))) == ["AAA", "BBB"]


def test_fewer_eligible_names_than_top_n_gives_no_view(tmp_path: Path) -> None:
    strategy = Nifty200Momentum(_config(tmp_path, top_n=5))
    assert strategy.generate(AT, list(DRIFTS), _view(_stocks())).is_empty()


def test_trend_off_gives_only_the_defensive_etf(tmp_path: Path) -> None:
    strategy = Nifty200Momentum(_config(tmp_path))
    view = _view(_stocks(), index=_path(-0.002))
    signals = strategy.generate(AT, list(DRIFTS), view)
    assert dict(signals.schema) == SIGNAL_SCHEMA
    # the ETF is not in the stock universe, and must still be named
    assert signals.rows() == [(OFF, 1.0, 1.0)]


@pytest.mark.parametrize(
    "index",
    [_path(0.001, days=200), _path(0.001, days=DAYS - 30)],
    ids=["warm_up", "stale"],
)
def test_unknown_trend_gives_no_view(tmp_path: Path, index: list[float]) -> None:
    strategy = Nifty200Momentum(_config(tmp_path))
    assert strategy.generate(AT, list(DRIFTS), _view(_stocks(), index=index)).is_empty()


def test_naive_asof_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AsOfError):
        Nifty200Momentum(_config(tmp_path)).generate(
            datetime(2021, 1, 1),  # noqa: DTZ001  (naive on purpose)
            list(DRIFTS),
            _view(_stocks()),
        )


@pytest.mark.parametrize(
    "params",
    [
        "lookbacks_months: [6, 12], skip_recent_months: 2, top_n: 2",
        "lookbacks_months: [6, 9], skip_recent_months: 1, top_n: 2",
        "lookbacks_months: [1, 12], skip_recent_months: 1, top_n: 2",
        "lookbacks_months: [], skip_recent_months: 1, top_n: 2",
        "lookbacks_months: [6, 12], skip_recent_months: 1, top_n: 0",
        "lookbacks_months: [6, 12], skip_recent_months: 1",
    ],
)
def test_unsupported_config_is_refused(tmp_path: Path, params: str) -> None:
    with pytest.raises(StrategyConfigError):
        Nifty200Momentum(_config(tmp_path, params))


@pytest.mark.leakage
def test_the_close_of_the_day_is_not_used_before_it_is_known(tmp_path: Path) -> None:
    stocks = _stocks()
    # on the last day the leaders' volatility explodes
    stocks["AAA"][-1] *= 20
    stocks["BBB"][-1] *= 20
    view = _view(stocks)
    strategy = Nifty200Momentum(_config(tmp_path))
    before = strategy.generate(AT - timedelta(seconds=1), list(DRIFTS), view)
    after = strategy.generate(AT, list(DRIFTS), view)
    assert _symbols(before) == ["AAA", "BBB"]
    assert _symbols(after) != _symbols(before)


@pytest.mark.leakage
@settings(max_examples=25, deadline=None)
@given(seed=st.integers(0, 10_000), cut=st.integers(260, 319))
def test_truncating_at_asof_changes_nothing(
    tmp_path_factory: pytest.TempPathFactory, seed: int, cut: int
) -> None:
    rng = np.random.default_rng(seed)
    stocks = {
        f"S{i}": [float(x) for x in 100 * np.exp(np.cumsum(rng.normal(0.0, 0.02, DAYS)))]
        for i in range(6)
    }
    index = _path(0.001)
    strategy = Nifty200Momentum(_config(tmp_path_factory.mktemp("cfg"), top_n=3))
    at = known_after(_day(cut))
    full = strategy.generate(at, list(stocks), _view(stocks, index))
    truncated = strategy.generate(
        at,
        list(stocks),
        _view({k: v[: cut + 1] for k, v in stocks.items()}, index[: cut + 1]),
    )
    assert full.height == 3
    assert full.equals(truncated)
    assert full["score"].to_list() == sorted(full["score"].to_list(), reverse=True)


def test_turnover_from_cash_and_between_two_books() -> None:
    assert turnover({}, {"A": 0.5, "B": 0.5}) == Turnover(bought=1.0, sold=0.0)
    moved = turnover({"A": 0.5, "B": 0.5}, {"B": 0.75, "C": 0.25})
    assert moved == Turnover(bought=0.5, sold=0.5)
    assert moved.traded == 1.0
    assert turnover({"A": 1.0}, {"A": 1.0}) == Turnover(bought=0.0, sold=0.0)


@pytest.mark.parametrize("weight", [-0.1, float("nan"), float("inf")])
def test_turnover_refuses_a_weight_that_cannot_be_held(weight: float) -> None:
    with pytest.raises(ValueError, match="weight"):
        turnover({}, {"A": weight})


_BOOKS = st.dictionaries(st.sampled_from("ABCDE"), st.floats(0.0, 1.0), max_size=5)


@given(old=_BOOKS, new=_BOOKS)
def test_turnover_balances_the_change_in_invested_weight(
    old: dict[str, float], new: dict[str, float]
) -> None:
    moved = turnover(old, new)
    assert moved.bought >= 0
    assert moved.sold >= 0
    assert moved.bought - moved.sold == pytest.approx(sum(new.values()) - sum(old.values()))
