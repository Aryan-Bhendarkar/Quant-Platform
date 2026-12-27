"""Index trend filter (P1-02): known crossing dates, unknown cases, config and leakage."""

from __future__ import annotations

import logging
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
from qp.strategies.base import SIGNAL_SCHEMA, NoViewReason, Strategy, StrategyConfigError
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


def _pair(on: dict[int, float], off: dict[int, float], sessions: int) -> FeatureView:
    """Both ETFs, each from its own closes by session, with the market open on every session."""
    rows = [(symbol, i, c) for symbol, path in ((ON, on), (OFF, off)) for i, c in path.items()]
    frame = pl.DataFrame(
        {
            "symbol": [symbol for symbol, _, _ in rows],
            "date": [_day(i) for _, i, _ in rows],
            "adj_close": [close for _, _, close in rows],
            "turnover": [1e6] * len(rows),
        }
    )
    return FeatureView(compute_features(frame, [_day(i) for i in range(sessions)]))


def _sampled(first: int, end: int) -> list[int]:
    """Sessions `first` to `end` - 1: the changes happen at the edges and a month (21) or two after
    the start, so those are all taken, and every 20th in between."""
    near = {first, first + 1, *range(first + 18, first + 24), *range(first + 40, first + 44)}
    return sorted({i for i in near | {end - 2, end - 1} | set(range(first, end, 20)) if i < end})


def _path(closes: list[float], *missing: int) -> dict[int, float]:
    return {i: c for i, c in enumerate(closes) if i not in missing}


# 0.1 and 0.5 leave the store without price features for a month; 2/3 is under its threshold
@pytest.mark.parametrize("factor", [0.1, 0.5, 2 / 3])
@pytest.mark.parametrize("at", [100, 300])
def test_a_risk_off_split_blocks_as_long_as_a_risk_on_split(factor: float, at: int) -> None:
    n = 600
    view = _pair(_path(_trend(n)), _path(_split([1000.0] * n, at, factor)), n)
    strategy = IndexTrendFilter()
    blocked = _sampled(max(at, 252), at + 252)
    days = [*range(252, at, 10), *blocked, *_sampled(at + 252, n)]
    held = {i: _held(strategy, view, known_after(_day(i))) for i in days}
    assert [i for i, h in held.items() if h is None] == blocked
    assert {h for h in held.values() if h is not None} == {ON}


@pytest.mark.parametrize("second", [301, 310, 320, 321, 322])
@pytest.mark.parametrize("etf", [ON, OFF])
def test_a_small_split_in_the_month_after_a_clean_one_is_not_hidden(etf: str, second: int) -> None:
    n = 640
    broken = _split(_split(_trend(n), 300, 0.1), second, 2 / 3)
    paths = {ON: _path(_trend(n)), OFF: _path([1000.0] * n), etf: _path(broken)}
    view = _pair(paths[ON], paths[OFF], n)
    strategy = IndexTrendFilter()
    for i in _sampled(300, second + 252):
        assert _held(strategy, view, known_after(_day(i))) is None, i
    # it may be seen only when it leaves the 1-month return, a month late
    assert _held(strategy, view, known_after(_day(second + 252 + 21))) == ON


@pytest.mark.parametrize("etf", [ON, OFF])
@pytest.mark.parametrize("factor", [0.1, 2 / 3, 1.0])
def test_a_gap_the_store_does_not_bridge_gives_no_view(etf: str, factor: float) -> None:
    # sessions 300-302 have no row, so no 1-month return can show what happened over them
    n = 600
    broken = _path(_split(_trend(n), 303, factor), 300, 301, 302)
    paths = {ON: _path(_trend(n)), OFF: _path([1000.0] * n), etf: broken}
    view = _pair(paths[ON], paths[OFF], n)
    strategy = IndexTrendFilter()
    for i in _sampled(303, 303 + 252):
        assert _held(strategy, view, known_after(_day(i))) is None, i
    assert _held(strategy, view, known_after(_day(n - 1))) == ON


@pytest.mark.parametrize("etf", [ON, OFF])
def test_one_missing_session_is_not_a_jump(etf: str) -> None:
    n = 340
    paths = {ON: _path(_trend(n)), OFF: _path([1000.0] * n)}
    del paths[etf][300]
    view = _pair(paths[ON], paths[OFF], n)
    for i in range(301, n):
        assert _held(IndexTrendFilter(), view, known_after(_day(i))) == ON, i


def test_no_view_when_the_risk_on_etf_has_no_row_for_the_newest_session() -> None:
    n = 300
    view = _pair(_path(_trend(n), n - 1), _path([1000.0] * n), n)
    assert _held(IndexTrendFilter(), view, known_after(_day(n - 2))) == ON
    assert _held(IndexTrendFilter(), view, known_after(_day(n - 1))) is None


def test_a_new_risk_off_etf_does_not_block_the_signal() -> None:
    n = 300
    new = {i: 1000.0 for i in range(270, n)}
    view = _pair(_path(_trend(n)), new, n)
    for i in range(270, n):
        assert _held(IndexTrendFilter(), view, known_after(_day(i))) == ON, i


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


# -- why there is no view -----------------------------------------------------


def _reason(view: FeatureView, at: datetime, universe: list[str] | None = None) -> object:
    result = IndexTrendFilter().evaluate(at, [ON, OFF] if universe is None else universe, view)
    assert result.no_view is None or result.signals.is_empty()
    return None if result.no_view is None else result.no_view.reason


def test_a_view_carries_no_reason() -> None:
    assert _reason(_view(_trend(300)), known_after(_day(299))) is None


def test_warm_up_and_a_missing_etf_say_there_are_no_index_features() -> None:
    reason = NoViewReason.NO_INDEX_FEATURES
    assert _reason(_view(_trend(252)), known_after(_day(251))) == reason
    assert _reason(_view(_trend(300), "OTHER"), known_after(_day(299))) == reason


@pytest.mark.parametrize("factor", [0.1, 0.5])
def test_features_left_out_over_a_clean_split_are_not_called_warm_up(factor: float) -> None:
    view = _view(_split(_trend(330), 310, factor))
    at = known_after(_day(310))
    assert _reason(view, at) == NoViewReason.INDEX_FEATURES_MISSING
    result = IndexTrendFilter().evaluate(at, [ON, OFF], view)
    assert result.no_view is not None
    assert str(_day(309)) in result.no_view.detail  # the last session that had them


def test_stale_features_say_so() -> None:
    at = known_after(_day(299 + MAX_STALE_DAYS + 1))
    assert _reason(_view(_trend(300)), at) == NoViewReason.STALE_FEATURES


def test_a_value_that_is_not_finite_says_so() -> None:
    table = (
        _view(_trend(300))
        .at(known_after(_day(299)))
        .with_columns(
            pl.when((pl.col("feature_name") == "ret_12m") & (pl.col("date") == _day(299)))
            .then(float("nan"))
            .otherwise(pl.col("value"))
            .alias("value")
        )
    )
    assert _reason(FeatureView(table), known_after(_day(299))) == NoViewReason.VALUE_NOT_FINITE


def test_an_unapplied_split_says_a_suspicious_jump() -> None:
    # a split of this size does not make the store leave the features out
    view = _view(_split(_trend(330), 310, 2 / 3))
    assert _reason(view, known_after(_day(310))) == NoViewReason.SUSPICIOUS_JUMP


def test_too_little_history_says_so() -> None:
    table = _view(_trend(300)).at(known_after(_day(299)))
    cut = table.filter((pl.col("date") > _day(200)) | (pl.col("feature_name") == "nothing"))
    assert _reason(FeatureView(cut), known_after(_day(299))) == NoViewReason.SHORT_HISTORY


def test_a_risk_on_etf_without_the_newest_session_says_features_missing() -> None:
    n = 300
    view = _pair(_path(_trend(n), n - 1), _path([1000.0] * n), n)
    assert _reason(view, known_after(_day(n - 1))) == NoViewReason.INDEX_FEATURES_MISSING


def test_a_risk_off_etf_that_stopped_says_so() -> None:
    n = 300
    view = _pair(_path(_trend(n)), _path([1000.0] * (n - 40)), n)
    assert _reason(view, known_after(_day(n - 1))) == NoViewReason.RISK_OFF_GAP


def test_a_universe_without_either_etf_says_so() -> None:
    view = _view(_trend(300))
    at = known_after(_day(299))
    assert _reason(view, at, ["TCS"]) == NoViewReason.ETF_NOT_IN_UNIVERSE


def test_no_view_is_logged_with_its_code(caplog: pytest.LogCaptureFixture) -> None:
    strategy = IndexTrendFilter()
    view = _view(_trend(300))
    with caplog.at_level(logging.WARNING, logger="qp.strategies"):
        assert not strategy.generate(known_after(_day(299)), strategy.symbols, view).is_empty()
        assert not caplog.records
        assert strategy.generate(known_after(_day(330)), strategy.symbols, view).is_empty()
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert "index_trend_filter" in message
    assert "stale_features" in message
