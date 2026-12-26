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


def _glide(closes: list[float], days: int = 10) -> list[float]:
    """The same path with every one-day step spread over the `days` sessions that end on it, so a
    large move is a trend and not a jump that looks like an unapplied split."""
    out = list(closes)
    for i in range(1, len(closes)):
        before, after = closes[i - 1], closes[i]
        if before != after:
            for k in range(1, days):
                out[i - k] = after * (before / after) ** (k / days)
    return out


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
    view = _view(_glide(closes))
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


def _trend(n: int) -> list[float]:
    """A steady rise: risk on once warmed up."""
    return [100.0 * 1.001**i for i in range(n)]


def _split(closes: list[float], at: int, factor: float) -> list[float]:
    """The closes as stored when a split on session `at` was never applied."""
    return [c * factor if i >= at else c for i, c in enumerate(closes)]


@pytest.mark.parametrize("factor", [0.1, 0.5, 2 / 3, 2.0, 10.0])
def test_an_unapplied_split_gives_no_view_until_it_leaves_the_window(factor: float) -> None:
    strategy = IndexTrendFilter()
    view = _view(_split(_trend(700), 300, factor))
    held = {i: _held(strategy, view, known_after(_day(i))) for i in range(252, 700)}
    # the 12-month return of session 552 starts from the close of session 300, after the split
    assert [i for i, h in held.items() if h is None] == list(range(300, 552))
    assert {h for h in held.values() if h is not None} == {ON}


@pytest.mark.parametrize("at", [1, 2, 20, 21, 22, 23, 43])
def test_an_unapplied_split_at_the_start_of_the_history_is_seen(at: int) -> None:
    view = _view(_split(_trend(330), at, 0.1))
    for i in range(252, at + 252):
        assert _held(IndexTrendFilter(), view, known_after(_day(i))) is None


def test_two_equal_splits_a_month_apart_do_not_hide_each_other() -> None:
    view = _view(_split(_split(_trend(700), 300, 0.5), 321, 0.5))
    for i in range(300, 321 + 252):
        assert _held(IndexTrendFilter(), view, known_after(_day(i))) is None


def test_an_unapplied_split_of_the_risk_off_etf_gives_no_view() -> None:
    n = 320
    frame = pl.DataFrame(
        {
            "symbol": [ON] * n + [OFF] * n,
            "date": [_day(i) for i in range(n)] * 2,
            "adj_close": _trend(n) + _split([1000.0] * n, 310, 0.1),
            "turnover": [1e6] * 2 * n,
        }
    )
    view = FeatureView(compute_features(frame))
    assert _held(IndexTrendFilter(), view, known_after(_day(309))) == ON
    assert _held(IndexTrendFilter(), view, known_after(_day(310))) is None


def test_a_crash_the_size_of_the_market_wide_limit_is_still_a_signal() -> None:
    # NSE halts trading for the day at a 20 percent index move: a real fall must switch to risk off
    closes = [100.0] * 300 + [80.0]
    assert _held(IndexTrendFilter(), _view(closes), known_after(_day(300))) == OFF


@pytest.mark.leakage
def test_an_unapplied_split_is_not_known_before_its_close() -> None:
    closes = _split(_trend(320), 310, 0.1)
    strategy = IndexTrendFilter()
    just_before = known_after(_day(310)) - timedelta(seconds=1)
    assert _held(strategy, _view(closes), just_before) == ON
    assert _held(strategy, _view(closes[:310]), just_before) == ON
    assert _held(strategy, _view(closes), known_after(_day(310))) is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), None])
@pytest.mark.parametrize(
    ("feature", "day"), [("ma200_dist", 299), ("ret_12m", 299), ("ret_1m", 299), ("ret_1m", 150)]
)
def test_a_value_that_is_not_finite_gives_no_view(
    feature: str, day: int, bad: float | None
) -> None:
    table = compute_features(
        pl.DataFrame(
            {
                "symbol": [ON] * 300,
                "date": [_day(i) for i in range(300)],
                "adj_close": _trend(300),
                "turnover": [1e6] * 300,
            }
        )
    )
    here = (pl.col("feature_name") == feature) & (pl.col("date") == _day(day))
    broken = table.with_columns(
        pl.when(here).then(pl.lit(bad, pl.Float64)).otherwise(pl.col("value")).alias("value")
    )
    at = known_after(_day(299))
    assert _held(IndexTrendFilter(), FeatureView(table), at) == ON
    assert _held(IndexTrendFilter(), FeatureView(broken), at) is None


@pytest.mark.parametrize("keep_from", [None, 290])
def test_no_view_when_the_window_cannot_be_checked_for_jumps(keep_from: int | None) -> None:
    table = compute_features(
        pl.DataFrame(
            {
                "symbol": [ON] * 300,
                "date": [_day(i) for i in range(300)],
                "adj_close": _trend(300),
                "turnover": [1e6] * 300,
            }
        )
    )
    kept = pl.lit(False) if keep_from is None else pl.col("date") >= _day(keep_from)
    table = table.filter((pl.col("feature_name") != "ret_1m") | kept)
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
    assert _held(strategy, _view(_glide(closes), "AAA"), known_after(_day(299))) == "AAA"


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
