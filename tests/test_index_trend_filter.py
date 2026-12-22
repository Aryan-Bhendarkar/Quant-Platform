"""Index trend filter (P1-02): known crossing dates, unknown cases, config and leakage."""

from __future__ import annotations

from collections.abc import Collection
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
from qp.strategies.index_trend_filter import MAX_STALE_DAYS, IndexTrendFilter

START = date(2020, 1, 1)
ON, OFF = "NIFTYBEES", "LIQUIDBEES"
_EMPTY = compute_features(
    pl.DataFrame(
        schema={
            "symbol": pl.String,
            "date": pl.Date,
            "adj_close": pl.Float64,
            "turnover": pl.Float64,
        }
    )
)


def _day(i: int) -> date:
    """Consecutive calendar days stand in for sessions: the windows count rows."""
    return START + timedelta(days=i)


def _view(closes: list[float], symbol: str = ON) -> FeatureView:
    frame = pl.DataFrame(
        {
            "symbol": [symbol] * len(closes),
            "date": [_day(i) for i in range(len(closes))],
            "adj_close": closes,
            "turnover": [1e6] * len(closes),
        }
    )
    return FeatureView(compute_features(frame))


def _held(strategy: IndexTrendFilter, view: FeatureView, at: datetime) -> str | None:
    signals = strategy.generate(at, strategy.symbols, view)
    if signals.is_empty():
        return None
    return str(signals.filter(pl.col("score") == 1.0)["symbol"].item())


def _switches(strategy: Strategy, view: FeatureView, days: range) -> list[tuple[int, str]]:
    assert isinstance(strategy, IndexTrendFilter)
    out: list[tuple[int, str]] = []
    for i in days:
        held = _held(strategy, view, known_after(_day(i)))
        if held is not None and (not out or out[-1][1] != held):
            out.append((i, held))
    return out


def test_parameters_come_from_the_repo_config() -> None:
    strategy = IndexTrendFilter()
    assert strategy.name == "index_trend_filter"
    assert strategy.role == {"sleeve", "gate"}
    assert strategy.rebalance == "weekly"
    assert strategy.symbols == [ON, OFF]


def test_switches_on_the_known_crossing_days() -> None:
    # flat at 100, up to 110 on day 300, down to 90 on day 400, back to 105 on day 450
    closes = [100.0] * 300 + [110.0] * 100 + [90.0] * 50 + [105.0] * 50
    switches = _switches(IndexTrendFilter(), _view(closes), range(len(closes)))
    # day 252 is the first with a full 12-month return (flat: risk off)
    assert switches == [(252, OFF), (300, ON), (400, OFF), (450, ON)]


@pytest.mark.parametrize(
    ("closes", "held"),
    [
        # above the 200-day average, 12-month return negative: still risk on
        ([200.0] * 60 + [100.0] * 240 + [150.0], ON),
        # below the average, 12-month return positive: still risk on
        ([50.0] * 60 + [200.0] * 240 + [150.0], ON),
        # below the average and a negative return: risk off
        ([200.0] * 300 + [150.0], OFF),
        # exactly on the average with a zero return: risk off
        ([100.0] * 301, OFF),
    ],
)
def test_either_condition_is_enough(closes: list[float], held: str) -> None:
    view = _view(closes)
    assert _held(IndexTrendFilter(), view, known_after(_day(len(closes) - 1))) == held


def test_output_columns_scores_and_universe() -> None:
    strategy = IndexTrendFilter()
    view = _view([100.0] * 300 + [110.0])
    at = known_after(_day(300))
    both = strategy.generate(at, strategy.symbols, view)
    assert dict(both.schema) == SIGNAL_SCHEMA
    assert both.rows() == [(ON, 1.0, 1.0), (OFF, 0.0, 1.0)]
    assert strategy.generate(at, [OFF, "TCS"], view).rows() == [(OFF, 0.0, 1.0)]
    assert strategy.generate(at, [], view).is_empty()


def test_no_view_in_warm_up_or_without_the_etf() -> None:
    strategy = IndexTrendFilter()
    assert _held(strategy, _view([100.0] * 252), known_after(_day(251))) is None
    assert _held(strategy, _view([100.0] * 300, "OTHER"), known_after(_day(299))) is None


def test_stale_features_give_no_view() -> None:
    strategy = IndexTrendFilter()
    view = _view([100.0] * 300)
    limit = known_after(_day(299 + MAX_STALE_DAYS))
    assert _held(strategy, view, limit) == OFF
    assert _held(strategy, view, limit + timedelta(days=1)) is None


def test_features_from_different_sessions_give_no_view() -> None:
    frame = pl.DataFrame(
        {
            "symbol": [ON] * 300,
            "date": [_day(i) for i in range(300)],
            "adj_close": [100.0] * 300,
            "turnover": [1e6] * 300,
        }
    )
    table = compute_features(frame)
    # the newest 12-month return is missing, so it is one session behind the average
    table = table.filter(~((pl.col("feature_name") == "ret_12m") & (pl.col("date") == _day(299))))
    assert _held(IndexTrendFilter(), FeatureView(table), known_after(_day(299))) is None


def test_only_the_rows_it_needs_are_asked_for() -> None:
    asked: list[tuple[object, object]] = []

    class Spy(FeatureView):
        def latest(
            self,
            asof: date | datetime,
            *,
            symbols: Collection[str] | None = None,
            feature_names: Collection[str] | None = None,
        ) -> pl.DataFrame:
            asked.append((symbols, feature_names))
            return super().latest(asof, symbols=symbols, feature_names=feature_names)

    strategy = IndexTrendFilter()
    strategy.generate(known_after(_day(299)), strategy.symbols, Spy(pl.DataFrame(_EMPTY)))
    assert asked == [([ON], ["ma200_dist", "ret_12m"])]


def test_naive_asof_is_refused() -> None:
    with pytest.raises(AsOfError):
        IndexTrendFilter().generate(
            datetime(2021, 1, 1),  # noqa: DTZ001  (naive on purpose)
            [ON],
            _view([100.0] * 300),
        )


@pytest.mark.leakage
def test_the_close_of_the_day_is_not_used_before_it_is_known() -> None:
    view = _view([100.0] * 300 + [110.0])
    strategy = IndexTrendFilter()
    assert _held(strategy, view, known_after(_day(300)) - timedelta(seconds=1)) == OFF
    assert _held(strategy, view, known_after(_day(300))) == ON


@pytest.mark.leakage
@settings(max_examples=25, deadline=None)
@given(seed=st.integers(0, 10_000), cut=st.integers(253, 399))
def test_truncating_at_asof_changes_nothing(seed: int, cut: int) -> None:
    steps = np.random.default_rng(seed).normal(0.0, 0.02, 400)
    closes = [float(x) for x in 100 * np.exp(np.cumsum(steps))]
    strategy = IndexTrendFilter()
    at = known_after(_day(cut))
    full = strategy.generate(at, strategy.symbols, _view(closes))
    truncated = strategy.generate(at, strategy.symbols, _view(closes[: cut + 1]))
    assert full.height == 2
    assert full.equals(truncated)


def _config(tmp_path: Path, params: str) -> Path:
    file = tmp_path / "strategies.yaml"
    file.write_text(
        "strategies:\n  index_trend_filter:\n    role: [gate]\n    rebalance: weekly\n"
        f"    params: {params}\n",
        encoding="utf-8",
    )
    return file


GOOD = "ma_days: 200, lookback_months: 6, risk_on_etf: AAA, risk_off_etf: BBB"


def test_a_different_config_changes_the_instruments_and_lookback(tmp_path: Path) -> None:
    strategy = IndexTrendFilter(_config(tmp_path, f"{{{GOOD}}}"))
    assert strategy.symbols == ["AAA", "BBB"]
    assert strategy.role == {"gate"}
    # below the average, but up over 6 months and down over 12
    closes = [300.0] * 60 + [100.0] * 120 + [200.0] * 119 + [150.0]
    assert _held(strategy, _view(closes, "AAA"), known_after(_day(299))) == "AAA"


@pytest.mark.parametrize(
    "params",
    [
        GOOD.replace("ma_days: 200", "ma_days: 150"),
        GOOD.replace("lookback_months: 6", "lookback_months: 9"),
        GOOD.replace("risk_off_etf: BBB", "risk_off_etf: AAA"),
        GOOD.replace(", risk_off_etf: BBB", ""),
    ],
)
def test_unsupported_config_is_refused(tmp_path: Path, params: str) -> None:
    with pytest.raises(StrategyConfigError):
        IndexTrendFilter(_config(tmp_path, f"{{{params}}}"))


def test_a_missing_config_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StrategyConfigError):
        IndexTrendFilter(tmp_path / "nowhere.yaml")
