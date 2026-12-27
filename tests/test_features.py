"""Feature store (P1-01): windows, warm-up, as_of convention and leakage."""

from __future__ import annotations

import math
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from filelock import FileLock, Timeout
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

import qp.features.build as build_module
import qp.features.compute as compute_module
import qp.features.store as store_module
from qp import cli
from qp.data import corporate_actions as ca
from qp.data import quality
from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year
from qp.features.build import LOCK_NAME, BuildError, build_features
from qp.features.compute import (
    FEATURE_NAMES,
    FEATURE_VERSION,
    compute_features,
    known_after,
    missing_allowed,
)
from qp.features.store import (
    AsOfError,
    FeatureVersionError,
    FeatureView,
    StaleFeaturesError,
    check_as_of,
    write_features,
)

START = date(2020, 1, 1)


def _days(n: int) -> list[date]:
    """n consecutive calendar days stand in for sessions: the windows count rows, not weekdays."""
    return [START + timedelta(days=i) for i in range(n)]


def _frame(closes: dict[str, list[float]], turnover: float = 1e6) -> pl.DataFrame:
    rows = []
    for symbol, series in closes.items():
        for day, close in zip(_days(len(series)), series, strict=True):
            rows.append({"symbol": symbol, "date": day, "adj_close": close, "turnover": turnover})
    return pl.DataFrame(rows)


def _value(table: pl.DataFrame, symbol: str, day: date, name: str) -> float | None:
    hit = table.filter(
        (pl.col("symbol") == symbol) & (pl.col("date") == day) & (pl.col("feature_name") == name)
    )
    assert hit.height <= 1
    return None if hit.is_empty() else float(hit["value"][0])


def _random_closes(n: int, seed: int, symbols: int = 1) -> dict[str, list[float]]:
    rng = np.random.default_rng(seed)
    out = {}
    for s in range(symbols):
        steps = rng.normal(0.0003, 0.015, n)
        out[f"S{s}"] = [float(x) for x in 100 * np.exp(np.cumsum(steps))]
    return out


# ---------------------------------------------------------------- definitions


def test_table_columns_and_version() -> None:
    table = compute_features(_frame(_random_closes(300, 1)))
    assert table.columns == ["symbol", "date", "feature_name", "value", "version", "as_of"]
    assert set(table["version"]) == {FEATURE_VERSION}
    assert set(table["feature_name"]) == set(FEATURE_NAMES)
    assert table["value"].null_count() == 0
    assert table["value"].is_nan().sum() == 0


def test_returns_follow_the_trading_day_windows() -> None:
    closes = _random_closes(300, 2)["S0"]
    table = compute_features(_frame({"S0": closes}))
    t = 280
    day = _days(300)[t]
    assert _value(table, "S0", day, "ret_1m") == pytest.approx(closes[t] / closes[t - 21] - 1)
    assert _value(table, "S0", day, "ret_3m") == pytest.approx(closes[t] / closes[t - 63] - 1)
    assert _value(table, "S0", day, "ret_6m") == pytest.approx(closes[t] / closes[t - 126] - 1)
    assert _value(table, "S0", day, "ret_12m") == pytest.approx(closes[t] / closes[t - 252] - 1)
    # skip-month: the same start, but the end is one month earlier (12-1 momentum)
    assert _value(table, "S0", day, "ret_12m_skip1") == pytest.approx(
        closes[t - 21] / closes[t - 252] - 1
    )
    assert _value(table, "S0", day, "ret_6m_skip1") == pytest.approx(
        closes[t - 21] / closes[t - 126] - 1
    )
    assert _value(table, "S0", day, "ret_3m_skip1") == pytest.approx(
        closes[t - 21] / closes[t - 63] - 1
    )


def test_vol_ma_and_adv() -> None:
    closes = _random_closes(300, 3)["S0"]
    table = compute_features(_frame({"S0": closes}, turnover=2e7))
    t = 250
    day = _days(300)[t]
    log_ret = np.diff(np.log(closes))
    window = log_ret[t - 20 : t]  # the 20 returns ending at t
    assert _value(table, "S0", day, "vol_20d") == pytest.approx(
        float(np.std(window, ddof=1) * math.sqrt(252))
    )
    window60 = log_ret[t - 60 : t]
    assert _value(table, "S0", day, "vol_60d") == pytest.approx(
        float(np.std(window60, ddof=1) * math.sqrt(252))
    )
    assert _value(table, "S0", day, "ma200_dist") == pytest.approx(
        closes[t] / float(np.mean(closes[t - 199 : t + 1])) - 1
    )
    assert _value(table, "S0", day, "adv_20d") == pytest.approx(2e7)


def test_warm_up_rows_are_absent_not_filled() -> None:
    table = compute_features(_frame(_random_closes(300, 4)))
    days = _days(300)
    first = {
        name: table.filter(pl.col("feature_name") == name)["date"].min() for name in FEATURE_NAMES
    }
    assert first["ret_1m"] == days[21]
    assert first["ret_12m"] == days[252]
    assert first["ret_12m_skip1"] == days[252]
    assert first["vol_20d"] == days[20]
    assert first["vol_60d"] == days[60]
    assert first["ma200_dist"] == days[199]
    assert first["adv_20d"] == days[19]


def test_a_gap_in_a_symbol_does_not_borrow_from_another() -> None:
    """B sorts second, so without a per-symbol window its first rows would read A's last rows.
    B also has a real gap: windows count B's own stored rows, never calendar days."""
    a = _random_closes(300, 5)["S0"]
    b_days = [d for i, d in enumerate(_days(300)) if not 100 <= i < 110]
    b_closes = [x * 7 for x in _random_closes(len(b_days), 6)["S0"]]
    b = pl.DataFrame({"symbol": "B", "date": b_days, "adj_close": b_closes, "turnover": 1e6})
    both = compute_features(pl.concat([_frame({"A": a}), b]))
    alone = compute_features(b)
    assert both.filter(pl.col("symbol") == "B").equals(alone)
    first = alone.filter(pl.col("feature_name") == "ret_12m")["date"].min()
    assert first == b_days[252]  # the 252nd stored row of B, not 252 calendar days
    assert first == b_days[0] + timedelta(days=262)  # the 10-day gap is not counted


@settings(max_examples=25, deadline=None)
@given(
    scale=st.floats(min_value=0.01, max_value=1000.0),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_scale_free_features_do_not_change_when_prices_are_rescaled(
    scale: float, seed: int
) -> None:
    """A split rescales price levels; returns, vol and the MA ratio must not notice."""
    closes = _random_closes(280, seed)["S0"]
    base = compute_features(_frame({"S0": closes}))
    scaled = compute_features(_frame({"S0": [c * scale for c in closes]}))
    joined = base.join(scaled, on=["symbol", "date", "feature_name"], suffix="_s")
    assert joined.height == base.height == scaled.height
    for left, right in zip(joined["value"], joined["value_s"], strict=True):
        assert right == pytest.approx(left, rel=1e-9, abs=1e-9)


@settings(max_examples=25, deadline=None)
@given(length=st.integers(min_value=1, max_value=260), seed=st.integers(0, 1000))
def test_window_alignment_and_nan_at_warm_up(length: int, seed: int) -> None:
    closes = _random_closes(length, seed)["S0"]
    table = compute_features(_frame({"S0": closes}))
    ret = table.filter(pl.col("feature_name") == "ret_3m")
    # exactly the rows with a full 63-day lookback exist, and no others
    assert ret.height == max(0, length - 63)
    for day, value in zip(ret["date"], ret["value"], strict=True):
        i = (day - START).days
        assert value == pytest.approx(closes[i] / closes[i - 63] - 1)


# ----------------------------------------------------------------- as_of rule


def test_as_of_is_the_close_of_the_day_plus_16_30_ist() -> None:
    table = compute_features(_frame(_random_closes(80, 7)))
    for day, as_of in zip(table["date"], table["as_of"], strict=True):
        assert as_of == known_after(day)
    assert known_after(date(2024, 3, 4)) == datetime(2024, 3, 4, 11, 0, tzinfo=UTC)


def test_view_at_a_date_means_before_that_days_session() -> None:
    """A date means 00:00 IST that day: the decision is taken before the open, so the close of
    the previous session is in and the same day's close is not."""
    table = compute_features(_frame(_random_closes(100, 8)))
    view = FeatureView(table)
    cut = _days(100)[90]
    seen = view.at(cut)
    assert seen["date"].max() == cut - timedelta(days=1)
    assert (seen["as_of"] <= datetime(2020, 1, 1, tzinfo=UTC) + timedelta(days=90)).all()


@pytest.mark.leakage
def test_view_at_excludes_rows_with_later_as_of() -> None:
    table = compute_features(_frame(_random_closes(300, 9, symbols=3)))
    view = FeatureView(table)
    for asof in (
        datetime(2020, 5, 1, 10, 59, tzinfo=UTC),  # one minute before the close is knowable
        datetime(2020, 5, 1, 11, 0, tzinfo=UTC),  # exactly when it becomes knowable
        datetime(2020, 9, 9, 3, 0, tzinfo=UTC),
        date(2020, 6, 1),
    ):
        seen = view.at(asof)
        bound = (
            asof
            if isinstance(asof, datetime)
            else datetime(asof.year, asof.month, asof.day, tzinfo=UTC)
            - timedelta(hours=5, minutes=30)
        )
        assert (seen["as_of"] <= bound).all()
        # nothing knowable was withheld
        assert seen.height == table.filter(pl.col("as_of") <= bound).height
    on_the_dot = view.at(datetime(2020, 5, 1, 11, 0, tzinfo=UTC))
    just_before = view.at(datetime(2020, 5, 1, 10, 59, tzinfo=UTC))
    assert on_the_dot["date"].max() == date(2020, 5, 1)
    assert just_before["date"].max() == date(2020, 4, 30)


def test_naive_datetimes_are_refused() -> None:
    view = FeatureView(compute_features(_frame(_random_closes(80, 10))))
    with pytest.raises(AsOfError):
        view.at(datetime(2020, 3, 1, 12, 0))  # noqa: DTZ001


def test_latest_gives_one_row_per_symbol_and_feature() -> None:
    table = compute_features(_frame(_random_closes(300, 11, symbols=2)))
    latest = FeatureView(table).latest(date(2020, 10, 15))
    assert latest.height == 2 * len(FEATURE_NAMES)
    assert latest["date"].max() == date(2020, 10, 14)


@pytest.mark.leakage
@pytest.mark.parametrize("method", ["at", "latest"])
def test_symbol_and_feature_filters_only_narrow_the_point_in_time_result(method: str) -> None:
    view = FeatureView(compute_features(_frame(_random_closes(300, 13, symbols=3))))
    asof = date(2020, 10, 15)
    query = getattr(view, method)
    everything = query(asof)
    symbol = everything["symbol"].min()
    names = list(FEATURE_NAMES[:2])
    keys = ["symbol", "date", "feature_name"]
    for symbols, features in [([symbol], None), (None, names), ([symbol], names)]:
        expected = everything
        if symbols is not None:
            expected = expected.filter(pl.col("symbol").is_in(symbols))
        if features is not None:
            expected = expected.filter(pl.col("feature_name").is_in(features))
        narrowed = query(asof, symbols=symbols, feature_names=features)
        assert 0 < narrowed.height < everything.height
        assert narrowed.sort(keys).equals(expected.sort(keys))
    # an empty list asks for nothing; only None means "no filter"
    assert query(asof, symbols=[]).is_empty()
    assert query(asof, feature_names=[]).is_empty()


@pytest.mark.leakage
def test_check_as_of_rejects_rows_stamped_before_the_close() -> None:
    table = compute_features(_frame(_random_closes(80, 12)))
    check_as_of(table)  # the honest table passes
    early = table.with_columns(
        (pl.col("as_of") - pl.duration(hours=12)).alias("as_of")  # known "at the open of the day"
    )
    with pytest.raises(AsOfError):
        check_as_of(early)


def test_write_and_reopen_round_trip(tmp_path: Path) -> None:
    table = compute_features(_frame(_random_closes(300, 13, symbols=2)))
    write_features(table, tmp_path)
    reopened = FeatureView.open(tmp_path)
    assert (
        reopened.at(datetime(2030, 1, 1, tzinfo=UTC))
        .sort("symbol", "date", "feature_name")
        .equals(table.sort("symbol", "date", "feature_name"))
    )


# -------------------------------------------------------------------- leakage


@pytest.mark.leakage
def test_truncating_prices_at_t_gives_identical_features_at_t() -> None:
    data = _random_closes(320, 14, symbols=3)
    full = compute_features(_frame(data))
    for t in (150, 260, 319):
        cut = _frame({s: v[: t + 1] for s, v in data.items()})
        truncated = compute_features(cut)
        day = _days(320)[t]
        left = full.filter(pl.col("date") == day).sort("symbol", "feature_name")
        right = truncated.filter(pl.col("date") == day).sort("symbol", "feature_name")
        assert left.height > 0
        assert left.equals(right)
        # and in fact every row up to t is unchanged
        assert (
            full.filter(pl.col("date") <= day)
            .sort("symbol", "date", "feature_name")
            .equals(truncated.sort("symbol", "date", "feature_name"))
        )


@pytest.mark.leakage
def test_a_planted_spike_after_asof_changes_nothing_at_asof() -> None:
    data = _random_closes(320, 15, symbols=2)
    t = 250
    base = compute_features(_frame(data))
    spiked = {s: [*v[: t + 1], *[x * 50 for x in v[t + 1 :]]] for s, v in data.items()}
    after = compute_features(
        _frame(spiked).with_columns(
            pl.when(pl.col("date") > _days(320)[t])
            .then(pl.col("turnover") * 1000)
            .otherwise(pl.col("turnover"))
            .alias("turnover")
        )
    )
    cutoff = known_after(_days(320)[t])
    view_base, view_after = FeatureView(base), FeatureView(after)
    left = view_base.at(cutoff).sort("symbol", "date", "feature_name")
    right = view_after.at(cutoff).sort("symbol", "date", "feature_name")
    assert left.height > 0
    assert left.equals(right)
    assert not view_base.at(datetime(2030, 1, 1, tzinfo=UTC)).equals(
        view_after.at(datetime(2030, 1, 1, tzinfo=UTC))
    )  # the spike is visible once it is knowable


def _rank_ic(wide: pl.DataFrame, feature: str, forward: str) -> float:
    """Mean over days of the Spearman correlation between a feature and the next-day return."""
    per_day = (
        wide.drop_nulls([feature, forward])
        .group_by("date")
        .agg(
            pl.corr(pl.col(feature).rank(), pl.col(forward).rank()).alias("ic"),
            pl.len().alias("n"),
        )
        .filter(pl.col("n") >= 10)
    )
    return float(per_day["ic"].drop_nans().mean())  # type: ignore[arg-type]


def _panel(seed: int, symbols: int = 40, days: int = 400) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Noise returns (no true edge), the features built from them, and the next-day return.

    The next-day return of D is what a close-to-next-open decision at D is paid; here it is
    close(D+1)/close(D)-1, the conservative stand-in for the open-to-open return.
    """
    closes = _random_closes(days, seed, symbols=symbols)
    prices = _frame(closes)
    feats = compute_features(prices)
    wide = feats.pivot(on="feature_name", index=["symbol", "date"], values="value")
    forward = prices.sort("symbol", "date").with_columns(
        (pl.col("adj_close").shift(-1).over("symbol") / pl.col("adj_close") - 1).alias("fwd")
    )
    return wide.join(forward.select("symbol", "date", "fwd"), on=["symbol", "date"]), feats


def _shift_forward(wide: pl.DataFrame, feature: str) -> pl.DataFrame:
    """The simulated leak: the value of day D+1 is read at day D."""
    return wide.sort("symbol", "date").with_columns(
        pl.col(feature).shift(-1).over("symbol").alias(feature)
    )


@pytest.mark.leakage
def test_shifting_features_one_day_forward_is_caught_by_the_reference_backtest() -> None:
    """The ticket's canary. With noise returns an honest ret_1m has no edge (rank-IC near 0). The
    same feature read one day early contains the very return it is paid on, so its rank-IC jumps.
    A pipeline whose features were secretly shifted like that would show the jump; this asserts
    the detector sees it."""
    wide, _ = _panel(seed=21)
    honest = _rank_ic(wide, "ret_1m", "fwd")
    leaky = _rank_ic(_shift_forward(wide, "ret_1m"), "ret_1m", "fwd")
    assert abs(honest) < 0.05
    assert leaky - honest > 0.1  # about 1/sqrt(21) = 0.22 in theory


@pytest.mark.leakage
def test_lagging_the_honest_features_one_day_does_not_cost_or_win_anything_real() -> None:
    """The other side of the canary: delaying honest features by a day must not change the edge
    by more than noise (a big drop would mean the edge was leaked in the first place)."""
    wide, _ = _panel(seed=22)
    lagged = wide.sort("symbol", "date").with_columns(
        pl.col("ret_1m").shift(1).over("symbol").alias("ret_1m")
    )
    assert abs(_rank_ic(lagged, "ret_1m", "fwd") - _rank_ic(wide, "ret_1m", "fwd")) < 0.05


@pytest.mark.leakage
def test_a_toy_long_only_backtest_wins_on_leaky_features_and_not_on_honest_ones() -> None:
    """Top-decile long-only on next-day return: honest features earn about the average stock,
    the shifted ones earn a clearly higher daily return."""
    wide, _ = _panel(seed=23)

    def top_decile_edge(frame: pl.DataFrame) -> float:
        picked = (
            frame.drop_nulls(["ret_1m", "fwd"])
            .with_columns(
                pl.col("ret_1m").rank().over("date").alias("r"), pl.len().over("date").alias("n")
            )
            .filter(pl.col("r") > pl.col("n") * 0.9)
            .group_by("date")
            .agg(pl.col("fwd").mean().alias("pick"))
        )
        market = frame.drop_nulls("fwd").group_by("date").agg(pl.col("fwd").mean().alias("mkt"))
        joined = picked.join(market, on="date")
        return float((joined["pick"] - joined["mkt"]).mean())  # type: ignore[arg-type]

    honest = top_decile_edge(wide)
    leaky = top_decile_edge(_shift_forward(wide, "ret_1m"))
    assert abs(honest) < 0.002
    assert leaky > 0.004


# --------------------------------------------------------- the real build path


def _store(data_dir: Path, rows: pl.DataFrame) -> None:
    """Lay `rows` (date, symbol, series, close, turnover) out as the price store expects."""
    full = rows.with_columns(
        *(pl.lit(None, dtype=t).alias(n) for n, t in SCHEMA.items() if n not in rows.columns)
    ).select(list(SCHEMA))
    for year in sorted(rows["date"].dt.year().unique().to_list()):
        write_year(data_dir, year, full.filter(pl.col("date").dt.year() == year))


def _true_prices(n: int, start: date, seed: int) -> tuple[list[date], list[float]]:
    days = [start + timedelta(days=i) for i in range(n)]
    return days, _random_closes(n, seed)["S0"]


def _split_adjuster(split_day: date) -> object:
    """A fake `adjust` that halves every price before `split_day` once the split is inside the
    frame (a point-in-time call: a frame that ends earlier has not seen the split)."""

    def adjust(prices: pl.DataFrame) -> pl.DataFrame:
        seen = prices["date"].max() >= split_day  # type: ignore[operator]
        factor = pl.when((pl.col("date") < split_day) & seen).then(0.5).otherwise(1.0)
        return prices.with_columns((pl.col("close") * factor).alias("adj_close"))

    return adjust


def _split_prices(days: list[date], closes: list[float], split_day: date) -> pl.DataFrame:
    """Raw prices: the true level halves on `split_day` (a 2:1 split)."""
    raw = [c if d < split_day else c / 2 for d, c in zip(days, closes, strict=True)]
    return pl.DataFrame(
        {"date": days, "symbol": "AAA", "series": "EQ", "close": raw, "turnover": 1e6}
    )


@pytest.mark.leakage
def test_build_features_end_to_end_with_a_later_split(tmp_path: Path) -> None:
    n = 900  # 2023-01-01 .. 2025-06-09: crosses the holdout start
    days, closes = _true_prices(n, date(2023, 1, 1), seed=31)
    split_day = days[500]
    eq = _split_prices(days, closes, split_day)
    other = eq.with_columns(
        pl.lit("BE").alias("series"), pl.lit("BBB").alias("symbol"), pl.col("close") * 3
    )
    _store(tmp_path / "full", pl.concat([eq, other]))
    report = build_features(tmp_path / "full", _split_adjuster(split_day))  # type: ignore[arg-type]

    table = FeatureView.open(tmp_path / "full").at(datetime(2030, 1, 1, tzinfo=UTC))
    assert set(table["symbol"]) == {"AAA"}  # only EQ
    assert table["date"].max() < date(2025, 1, 1)  # nothing from the holdout
    assert report.last_date == date(2024, 12, 31)
    assert [p.name for p in report.files] == ["features_2023.parquet", "features_2024.parquet"]
    assert all(p.exists() for p in report.files)
    assert report.rows == table.height

    # the split rescaled earlier levels, yet the stored features equal those of the true series
    research = [(d, c) for d, c in zip(days, closes, strict=True) if d < date(2025, 1, 1)]
    truth = compute_features(
        pl.DataFrame(
            {
                "symbol": "AAA",
                "date": [d for d, _ in research],
                "adj_close": [c for _, c in research],
                "turnover": 1e6,
            }
        )
    )
    key = ["symbol", "date", "feature_name"]
    joined = table.join(truth, on=key, suffix="_t")
    assert joined.height == table.height == truth.height
    for left, right in zip(joined["value"], joined["value_t"], strict=True):
        assert left == pytest.approx(right, rel=1e-9, abs=1e-9)

    # features at D equal a build that only had data up to D (before and after the split)
    for t in (400, 520, 700):
        cut_dir = tmp_path / f"cut{t}"
        _store(cut_dir, pl.concat([eq, other]).filter(pl.col("date") <= days[t]))
        build_features(cut_dir, _split_adjuster(split_day))  # type: ignore[arg-type]
        cut = FeatureView.open(cut_dir).at(datetime(2030, 1, 1, tzinfo=UTC))
        day = days[t]
        left = table.filter(pl.col("date") == day).sort(key)
        right = cut.filter(pl.col("date") == day).sort(key)
        assert left.height > 0
        for a, b in zip(left["value"], right["value"], strict=True):
            assert a == pytest.approx(b, rel=1e-9, abs=1e-9)


# ------------------------------------------------------------------- renames


def _two_spells(split: int, n: int, seed: int) -> pl.DataFrame:
    closes = _random_closes(n, seed)["S0"]
    return pl.DataFrame(
        {
            "symbol": ["OLD" if i < split else "NEW" for i in range(n)],
            "security_key": "SEC1",
            "date": _days(n),
            "adj_close": closes,
            "turnover": 1e6,
        }
    )


def test_a_renamed_company_keeps_its_history_across_the_rename() -> None:
    frame = _two_spells(split=200, n=400, seed=41)
    table = compute_features(frame)
    closes = frame["adj_close"].to_list()
    t = 300  # 100 rows after the rename: only the old name's rows can fill a 12-month window
    assert _value(table, "NEW", _days(400)[t], "ret_12m") == pytest.approx(
        closes[t] / closes[t - 252] - 1
    )
    first = table.filter(pl.col("feature_name") == "ret_12m")["date"].min()
    assert first == _days(400)[252]
    assert set(table["symbol"]) == {"OLD", "NEW"}  # the label stays the name of the day
    assert not table.select("symbol", "date", "feature_name").is_duplicated().any()


def test_without_a_security_key_a_rename_still_splits_the_series() -> None:
    """No key given (no security master): the symbol is the key, as before."""
    frame = _two_spells(split=200, n=400, seed=41).drop("security_key")
    table = compute_features(frame)
    assert _value(table, "NEW", _days(400)[300], "ret_12m") is None


def test_two_symbols_of_one_company_on_the_same_day_give_one_row() -> None:
    """A company listed under two symbols at once (overlap): one series, the busier row wins."""
    base = _two_spells(split=0, n=300, seed=42)
    twin = base.with_columns(pl.lit("TWIN").alias("symbol"), pl.col("turnover") / 10)
    table = compute_features(pl.concat([base, twin]))
    assert not table.select("symbol", "date", "feature_name").is_duplicated().any()
    assert set(table["symbol"]) == {"NEW"}
    assert table.equals(compute_features(base))


# ------------------------------------------------------------- crash safety


def test_a_failed_build_leaves_the_previous_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    days, closes = _true_prices(400, date(2023, 1, 1), seed=51)
    _store(tmp_path, _split_prices(days, closes, date(2030, 1, 1)))
    build_features(tmp_path, _split_adjuster(date(2030, 1, 1)))  # type: ignore[arg-type]
    before = {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")}
    assert before

    calls = {"n": 0}
    real = build_module.write_features

    def flaky(*args: object, **kwargs: object) -> list[Path]:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(build_module, "write_features", flaky)
    with pytest.raises(OSError, match="disk full"):
        build_features(tmp_path, _split_adjuster(date(2030, 1, 1)))  # type: ignore[arg-type]
    after = {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")}
    assert after == before


def test_a_failed_swap_puts_the_previous_table_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old table is already moved aside when the new one cannot be moved in (on Windows, a
    reader holding a file open is enough)."""
    days, closes = _true_prices(400, date(2023, 1, 1), seed=52)
    _store(tmp_path, _split_prices(days, closes, date(2030, 1, 1)))
    build_features(tmp_path, _split_adjuster(date(2030, 1, 1)))  # type: ignore[arg-type]
    before = {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")}
    assert before

    real = Path.replace

    def flaky(self: Path, target: Path) -> Path:
        if self.parent.name == "features_building" and self.name == "features":
            raise PermissionError("the file is in use")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    with pytest.raises(PermissionError, match="in use"):
        build_features(tmp_path, _split_adjuster(date(2030, 1, 1)))  # type: ignore[arg-type]
    after = {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")}
    assert after == before
    assert not (tmp_path / "features_old").exists()


def test_a_process_killed_between_the_two_renames_is_repaired_by_the_next_build(
    tmp_path: Path,
) -> None:
    """Killed after the old table moved aside: the next build puts it back before anything else,
    so that build failing too still leaves a table."""
    days, closes = _true_prices(400, date(2023, 1, 1), seed=53)
    _store(tmp_path, _split_prices(days, closes, date(2030, 1, 1)))
    build_features(tmp_path, _split_adjuster(date(2030, 1, 1)))  # type: ignore[arg-type]
    before = {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")}
    (tmp_path / "features").rename(tmp_path / "features_old")

    def broken(_: pl.DataFrame) -> pl.DataFrame:
        raise RuntimeError("no actions")

    with pytest.raises(RuntimeError, match="no actions"):
        build_features(tmp_path, broken)
    assert {p.name: p.read_bytes() for p in (tmp_path / "features").glob("*")} == before


# ------------------------------------------- BE/BZ days and missing sessions


def _series_prices(
    days: list[date], closes: list[float], series: list[str], symbol: str = "AAA"
) -> pl.DataFrame:
    return pl.DataFrame(
        {"date": days, "symbol": symbol, "series": series, "close": closes, "turnover": 1e6}
    )


def _no_actions(prices: pl.DataFrame) -> pl.DataFrame:
    return prices.with_columns(pl.col("close").alias("adj_close"))


def _built(data_dir: Path) -> pl.DataFrame:
    return FeatureView.open(data_dir).at(datetime(2030, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize("other", ["BE", "BZ"])
def test_days_in_be_or_bz_count_in_the_windows_but_give_no_rows(tmp_path: Path, other: str) -> None:
    """A stock moved to trade-for-trade for 50 sessions: 12 months stays 252 sessions."""
    days, closes = _true_prices(400, date(2023, 1, 1), seed=61)
    series = [other if 150 <= i < 200 else "EQ" for i in range(400)]
    prices = _series_prices(days, closes, series).with_columns(
        pl.when(pl.col("series") == other).then(3e6).otherwise(1e6).alias("turnover")
    )
    _store(tmp_path, prices)
    build_features(tmp_path, _no_actions)
    table = _built(tmp_path)
    assert _value(table, "AAA", days[300], "ret_12m") == pytest.approx(closes[300] / closes[48] - 1)
    assert _value(table, "AAA", days[200], "ret_1m") == pytest.approx(closes[200] / closes[179] - 1)
    # 15 of the 20 sessions ending at 204 were in BE/BZ
    assert _value(table, "AAA", days[204], "adv_20d") == pytest.approx((15 * 3e6 + 5 * 1e6) / 20)
    traded_elsewhere = set(days[150:200])
    assert not traded_elsewhere & set(table["date"])
    assert days[199 + 1] in set(table["date"])


def test_other_series_never_enter_the_windows(tmp_path: Path) -> None:
    """Only EQ, BE and BZ are equity: a bond-like series is not a day the share traded."""
    days, closes = _true_prices(300, date(2023, 1, 1), seed=62)
    full = _series_prices(days, closes, ["EQ"] * 300, symbol="FULL")
    odd = _series_prices(days, closes, ["N1" if i == 280 else "EQ" for i in range(300)])
    odd = odd.with_columns(
        pl.when(pl.col("series") == "N1")
        .then(9.9e9)
        .otherwise(pl.col("turnover"))
        .alias("turnover")
    )
    _store(tmp_path, pl.concat([full, odd]))
    build_features(tmp_path, _no_actions)
    assert _value(_built(tmp_path), "AAA", days[290], "adv_20d") == pytest.approx(1e6)


def test_a_window_over_a_long_suspension_is_absent_until_the_hole_has_passed(
    tmp_path: Path,
) -> None:
    n = 700
    days, closes = _true_prices(n, date(2023, 1, 1), seed=63)
    steady = _series_prices(days, closes, ["EQ"] * n, symbol="STEADY")
    traded = [i for i in range(n) if not 300 <= i < 340]  # 40 sessions with no row at all
    holed = _series_prices([days[i] for i in traded], [closes[i] for i in traded], ["EQ"] * 660)
    _store(tmp_path, pl.concat([steady, holed]))
    build_features(tmp_path, _no_actions)
    table = _built(tmp_path)
    mine = table.filter(pl.col("symbol") == "AAA")
    names = {
        "ret_1m": 21, "ret_3m": 63, "ret_6m": 126, "ret_12m": 252, "ret_3m_skip1": 63,
        "ret_6m_skip1": 126, "ret_12m_skip1": 252, "vol_20d": 20, "vol_60d": 60,
        "ma200_dist": 199, "adv_20d": 19,
    }  # fmt: skip
    assert set(names) == set(FEATURE_NAMES)
    for name, back in names.items():
        have = set(mine.filter(pl.col("feature_name") == name)["date"])
        assert days[299] in have, name  # the day before the hole
        # row `traded.index(340) + back - 1` is the last whose window still starts before the hole
        assert not have & set(days[340 : 340 + back]), name
        assert days[340 + back] in have, name
    # the stock that never stopped keeps every row
    assert _value(table, "STEADY", days[345], "ret_12m") == pytest.approx(
        closes[345] / closes[93] - 1
    )


def test_missing_allowed_is_one_session_in_twenty() -> None:
    assert {n: missing_allowed(n) for n in (20, 21, 60, 63, 126, 200, 252)} == {
        20: 1, 21: 1, 60: 3, 63: 3, 126: 6, 200: 10, 252: 12,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("name", "window"), [("ret_1m", 21), ("ret_3m", 63), ("ret_12m", 252), ("adv_20d", 20)]
)
def test_the_tolerance_is_exact(name: str, window: int) -> None:
    allowed = missing_allowed(window)
    closes = _random_closes(400, 64)["S0"]
    frame = _frame({"S0": closes})
    for gap in (allowed, allowed + 1):
        kept = frame.filter(~pl.col("date").is_in(_days(400)[380 : 380 + gap]))
        table = compute_features(kept, sessions=_days(400))
        got = _value(table, "S0", _days(400)[395], name)
        assert (got is not None) == (gap == allowed)


@pytest.mark.leakage
def test_the_gap_and_jump_rules_use_nothing_after_the_day() -> None:
    """With holes, an unexplained halving and a one-day spike, a build cut at t gives the same rows
    as the full one: also on the spike day itself, before anybody knows that it reverses."""
    closes = _random_closes(420, 65)["S0"]
    closes = [c / 2 if i >= 330 else c for i, c in enumerate(closes)]
    closes[300] *= 0.5  # a bad print, undone the next day
    frame = _frame({"S0": closes, "S1": _random_closes(420, 66)["S0"]})
    holed = frame.filter(~((pl.col("symbol") == "S0") & pl.col("date").is_in(_days(420)[280:283])))
    full = compute_features(holed, sessions=_days(420))
    for t in (282, 283, 300, 301, 329, 330, 331, 400):
        day = _days(420)[t]
        cut = compute_features(holed.filter(pl.col("date") <= day), sessions=_days(420)[: t + 1])
        assert full.filter(pl.col("date") <= day).equals(cut)


# ------------------------------------------------- unexplained price jumps


def test_a_window_over_an_unapplied_split_is_absent() -> None:
    """WIPRO 2005-08-22: the close halves and no action says why, so a 12-month return across it
    would read -50%. ADV is rupees traded: a split does not touch it."""
    n, jump = 700, 300
    closes = _random_closes(n, 71)["S0"]
    raw = [c / 2 if i >= jump else c for i, c in enumerate(closes)]
    table = compute_features(_frame({"S0": raw}))
    days = _days(n)
    back = {"ret_1m": 21, "ret_3m": 63, "ret_12m": 252, "vol_20d": 20, "vol_60d": 60}
    for name, length in {**back, "ma200_dist": 199}.items():
        have = set(table.filter(pl.col("feature_name") == name)["date"])
        assert days[jump - 1] in have, name
        assert not have & set(days[jump : jump + length]), name
        assert days[jump + length] in have, name
    # the skip-month return ends 21 rows back, so the jump enters its window 21 rows later
    skip = set(table.filter(pl.col("feature_name") == "ret_12m_skip1")["date"])
    assert days[jump + 20] in skip
    assert not skip & set(days[jump + 21 : jump + 252])
    assert days[jump + 252] in skip
    adv = table.filter(pl.col("feature_name") == "adv_20d")
    assert adv.height == n - 19


def test_a_large_move_that_is_no_clean_ratio_is_kept() -> None:
    """A real crash is information: only moves that look like a split or bonus are distrusted."""
    closes = _random_closes(400, 72)["S0"]
    day = 300
    crashed = [c * 0.45 / (closes[day] / closes[day - 1]) if i >= day else c
               for i, c in enumerate(closes)]  # fmt: skip
    table = compute_features(_frame({"S0": crashed}))
    assert _value(table, "S0", _days(400)[day], "ret_1m") == pytest.approx(
        crashed[day] / crashed[day - 21] - 1
    )


def test_the_jump_rule_is_the_quality_rule_without_the_next_day() -> None:
    """The constants are restated (feature code may not import qp.data), so they are pinned here;
    and every jump the quality check calls `inferred` is one the features refuse to cross."""
    assert compute_module.MOVE_THRESHOLD == quality.MOVE_THRESHOLD
    assert compute_module.CLEAN_TOLERANCE == quality.CLEAN_TOLERANCE
    assert set(compute_module.CLEAN_RATIOS) == set(quality.CANDIDATES)
    ratios = [float(x) for x in np.exp(np.linspace(math.log(0.03), math.log(30), 400))]
    for ratio in ratios:
        inferred = abs(ratio - 1) > quality.MOVE_THRESHOLD and quality._nearest(ratio) is not None
        extreme = min(ratio, 1 / ratio) < compute_module.EXTREME_RATIO
        table = compute_features(_frame({"S0": [100.0] * 30 + [100.0 * ratio] * 5}))
        absent = _value(table, "S0", _days(35)[30], "ret_1m") is None
        assert absent == (inferred or extreme), ratio


@pytest.mark.parametrize(
    ("ratio", "absent"),
    [
        (0.0727, True),  # ITC 2005-09-21: 10:1 split and 1:2 bonus (1/15), and up 9% on the day
        (0.1314, True),  # GUJAMBCEM 2005-06-20: 5:1 split and 1:2 bonus (2/15)
        (0.0100, True),  # GOLDBEES 2019-12-19: 100:1 unit split
        (0.2117, True),  # HCL-INSYS 2005-07-08: 5:1 split, and up 6% on the day
        (1 / 0.0727, True),  # the mirror image, a consolidation
        (0.2249, False),  # SATYAMCOMP 2009-01-07: a real fall of 78%, which has to stay visible
        (0.2295, False),  # OCL 2005-08-02: a 5:1 split up 15%; too close to SATYAMCOMP to tell
    ],
)
def test_combined_splits_and_bonuses_are_jumps_and_a_real_crash_is_not(
    ratio: float, absent: bool
) -> None:
    table = compute_features(_frame({"S0": [100.0] * 30 + [100.0 * ratio] * 5}))
    assert (_value(table, "S0", _days(35)[30], "ret_1m") is None) == absent


# ----------------------------------------------- renames through the real build


def _master(*spells: tuple[str, str, date, date | None]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"security_id": sid, "symbol": symbol, "valid_from": a, "valid_to": b, "as_of": a}
            for sid, symbol, a, b in spells
        ],
        schema={
            "security_id": pl.String,
            "symbol": pl.String,
            "valid_from": pl.Date,
            "valid_to": pl.Date,
            "as_of": pl.Date,
        },
    )


def _renamed(n: int, split: int) -> tuple[list[date], list[float], pl.DataFrame, pl.DataFrame]:
    days, closes = _true_prices(n, date(2023, 1, 1), seed=81)
    prices = _series_prices(days, closes, ["EQ"] * n).with_columns(
        pl.when(pl.col("date") < days[split])
        .then(pl.lit("OLD"))
        .otherwise(pl.lit("NEW"))
        .alias("symbol")
    )
    history = _master(("S1", "OLD", days[0], days[split - 1]), ("S1", "NEW", days[split], None))
    return days, closes, prices, history


def test_a_rename_is_one_series_through_the_real_build(tmp_path: Path) -> None:
    days, closes, prices, history = _renamed(400, 200)
    _store(tmp_path, prices)
    actions = pl.DataFrame(schema=ca.ACTION_SCHEMA)

    def adjust(frame: pl.DataFrame) -> pl.DataFrame:
        return ca.adjusted_prices(frame, actions, days[-1], history, keep_key=True)

    build_features(tmp_path, adjust)
    assert _value(_built(tmp_path), "NEW", days[300], "ret_12m") == pytest.approx(
        closes[300] / closes[48] - 1
    )


def _features_build(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> tuple[int, str]:
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    result = CliRunner().invoke(cli.app, ["features", "build"])
    return result.exit_code, result.output


def test_the_cli_build_joins_a_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    days, closes, prices, history = _renamed(400, 200)
    _store(tmp_path, prices)
    ca.write_actions(pl.DataFrame(schema=ca.ACTION_SCHEMA), tmp_path)
    master = tmp_path / "reference" / "security_master"
    master.mkdir(parents=True)
    history.write_parquet(master / "symbol_history.parquet")
    code, output = _features_build(monkeypatch, tmp_path)
    assert code == 0, output
    assert _value(_built(tmp_path), "NEW", days[300], "ret_12m") == pytest.approx(
        closes[300] / closes[48] - 1
    )


@pytest.mark.parametrize("empty", [False, True])
def test_the_cli_build_refuses_to_run_without_the_symbol_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty: bool
) -> None:
    """Without it every rename would silently cut a company's history in two."""
    _, _, prices, history = _renamed(400, 200)
    _store(tmp_path, prices)
    ca.write_actions(pl.DataFrame(schema=ca.ACTION_SCHEMA), tmp_path)
    if empty:
        master = tmp_path / "reference" / "security_master"
        master.mkdir(parents=True)
        history.clear().write_parquet(master / "symbol_history.parquet")
    code, output = _features_build(monkeypatch, tmp_path)
    assert code == 1
    assert "symbol_history.parquet" in output
    assert not (tmp_path / "features").exists()


# ----------------------------------------------------- version and staleness


def test_a_table_of_another_feature_version_is_refused(tmp_path: Path) -> None:
    """v1 windows skipped BE/BZ days; reading such a table as if it were current must fail."""
    assert FEATURE_VERSION != "v1"
    table = compute_features(_frame(_random_closes(80, 91)))
    write_features(table.with_columns(pl.lit("v1").alias("version")), tmp_path)
    with pytest.raises(FeatureVersionError, match="v1"):
        FeatureView.open(tmp_path)
    write_features(table, tmp_path)
    assert FeatureView.open(tmp_path).at(date(2030, 1, 1)).height == table.height


def test_latest_can_refuse_values_older_than_an_age() -> None:
    """GONE stopped trading on day 99; without a limit its last values are returned for ever."""
    closes = _random_closes(300, 92, symbols=2)
    table = compute_features(_frame({"LIVE": closes["S0"], "GONE": closes["S1"][:100]}))
    view = FeatureView(table)
    asof = known_after(_days(300)[150])
    assert set(view.latest(asof)["symbol"]) == {"LIVE"}  # older values only when asked for
    assert set(view.latest(asof, max_age=timedelta(days=3650))["symbol"]) == {"LIVE", "GONE"}
    assert set(view.latest(asof, max_age=timedelta(days=10))["symbol"]) == {"LIVE"}
    # the limit is inclusive: exactly 51 days old is still in
    assert set(view.latest(asof, max_age=timedelta(days=51))["symbol"]) == {"LIVE", "GONE"}
    assert set(view.latest(asof, max_age=timedelta(days=50))["symbol"]) == {"LIVE"}
    with pytest.raises(ValueError, match="max_age"):
        view.latest(asof, max_age=timedelta(days=-1))


def _jump_and_gap() -> FeatureView:
    """STEADY trades every day. JUMP halves on day 300 with no action. GAP has no rows on days
    300-339, then trades again."""
    closes = _random_closes(420, 93, symbols=3)
    jump = [c / 2 if i >= 300 else c for i, c in enumerate(closes["S1"])]
    frame = _frame({"STEADY": closes["S0"], "JUMP": jump, "GAP": closes["S2"]})
    hole = (pl.col("symbol") == "GAP") & pl.col("date").is_in(_days(420)[300:340])
    return FeatureView(compute_features(frame.filter(~hole), sessions=_days(420)))


@pytest.mark.parametrize(
    ("symbol", "day"), [("JUMP", 300), ("JUMP", 345), ("GAP", 340), ("GAP", 345)]
)
def test_latest_never_serves_a_value_from_before_a_jump_or_a_gap(symbol: str, day: int) -> None:
    """The window is null today, so there is no value today: the one from day 299 is not current."""
    view, today = _jump_and_gap(), _days(420)[day]
    rows = view.latest(known_after(today))
    assert set(rows["date"]) == {today}
    assert _value(rows, symbol, today, "ma200_dist") is None
    assert _value(rows, "STEADY", today, "ma200_dist") is not None
    # the caller that names one symbol and one feature gets nothing either, not day 299
    named = {"symbols": [symbol], "feature_names": ["ma200_dist"]}
    assert view.latest(known_after(today), **named).is_empty()  # type: ignore[arg-type]
    # asking for older values is explicit
    old = view.latest(known_after(today), **named, max_age=timedelta(days=60))  # type: ignore[arg-type]
    assert old["date"].to_list() == [_days(420)[299]]


def test_latest_during_a_suspension_has_no_rows_for_the_share() -> None:
    """The newest session comes from every known row, not from the rows asked for: alone, GAP's own
    newest day would look current."""
    view, today = _jump_and_gap(), _days(420)[320]
    assert view.latest(known_after(today), symbols=["GAP"]).is_empty()
    assert not view.latest(known_after(today), symbols=["STEADY"]).is_empty()


def test_latest_on_a_day_without_a_session_gives_the_last_one() -> None:
    """A weekend, a holiday or the morning before the open: the last completed session counts."""
    table = compute_features(_frame(_random_closes(300, 94)))
    rows = FeatureView(table).latest(_days(300)[299] + timedelta(days=4))
    assert set(rows["date"]) == {_days(300)[299]}
    assert FeatureView(table).latest(date(2019, 1, 1)).is_empty()


def test_an_eq_row_wins_over_a_busier_be_row_of_the_same_company() -> None:
    """Only EQ days give rows, so keeping the busier BE row would lose the company's EQ day."""
    base = _two_spells(split=0, n=300, seed=43).with_columns(pl.lit("EQ").alias("series"))
    twin = base.with_columns(
        pl.lit("TWIN").alias("symbol"),
        pl.lit("BE").alias("series"),
        pl.col("adj_close") * 3,
        pl.col("turnover") * 10,
    )
    table = compute_features(pl.concat([twin, base]))
    assert set(table["symbol"]) == {"NEW"}
    assert table.equals(compute_features(base))


# ------------------------------------------------------- one build at a time


def _small_store(data_dir: Path, seed: int) -> dict[str, bytes]:
    """A price store over two years and a first feature table built from it."""
    days, closes = _true_prices(500, date(2023, 1, 1), seed=seed)
    _store(data_dir, _series_prices(days, closes, ["EQ"] * 500))
    build_features(data_dir, _no_actions)
    return _table_files(data_dir)


def _table_files(data_dir: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (data_dir / "features").glob("*")}


def test_a_second_build_is_refused_while_one_runs(tmp_path: Path) -> None:
    before = _small_store(tmp_path, 95)
    refused = []

    def adjust(prices: pl.DataFrame) -> pl.DataFrame:
        with pytest.raises(Timeout):
            build_features(tmp_path, _no_actions)
        refused.append(True)
        return _no_actions(prices)

    build_features(tmp_path, adjust)
    assert refused == [True]
    assert _table_files(tmp_path) == before


def test_the_cli_says_that_another_build_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, prices, history = _renamed(400, 200)
    _store(tmp_path, prices)
    ca.write_actions(pl.DataFrame(schema=ca.ACTION_SCHEMA), tmp_path)
    master = tmp_path / "reference" / "security_master"
    master.mkdir(parents=True)
    history.write_parquet(master / "symbol_history.parquet")
    with FileLock(tmp_path / LOCK_NAME, timeout=0):
        code, output = _features_build(monkeypatch, tmp_path)
    assert code == 1
    assert "another" in output
    assert not (tmp_path / "features").exists()


def test_a_build_without_any_feature_row_keeps_the_old_table(tmp_path: Path) -> None:
    before = _small_store(tmp_path, 97)
    with pytest.raises(BuildError, match="no feature rows"):
        build_features(tmp_path, lambda prices: _no_actions(prices).head(5))
    assert _table_files(tmp_path) == before


@pytest.mark.parametrize("damage", ["year missing", "rows missing", "extra year"])
def test_a_partial_staging_table_is_never_swapped_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    before = _small_store(tmp_path, 96)
    real = build_module.write_features

    def lossy(table: pl.DataFrame, data_dir: Path, *, replace: bool = True) -> list[Path]:
        written = real(table, data_dir, replace=replace)
        if table["date"].dt.year().max() == 2024:
            first = written[0].with_name("features_2023.parquet")
            if damage == "year missing":
                first.unlink()
            elif damage == "rows missing":
                pl.read_parquet(first).head(-1).write_parquet(first)
            else:
                pl.read_parquet(first).write_parquet(first.with_name("features_1999.parquet"))
        return written

    monkeypatch.setattr(build_module, "write_features", lossy)
    with pytest.raises(BuildError, match=r"2023|1999"):
        build_features(tmp_path, _no_actions)
    assert _table_files(tmp_path) == before


# ------------------------------------------- features older than the corporate-action table


def _actions(*rows: tuple[date, str, str, float | None]) -> pl.DataFrame:
    """(ex_date, kind, status, factor) rows on AAA, in the shape of the stored table."""
    records = [
        {name: None for name in ca.ACTION_SCHEMA}
        | {
            "symbol": "AAA",
            "ex_date": ex,
            "as_of": ex,
            "kind": kind,
            "status": status,
            "factor": factor,
        }
        for ex, kind, status, factor in rows
    ]
    return pl.DataFrame(records, schema=ca.ACTION_SCHEMA)


SPLIT = (date(2023, 6, 1), "split", ca.APPLIED, 0.5)


def _built_with(data_dir: Path, table: pl.DataFrame) -> None:
    days, closes = _true_prices(300, date(2023, 1, 1), seed=99)
    _store(data_dir, _series_prices(days, closes, ["EQ"] * 300))
    ca.write_actions(table, data_dir)
    build_features(data_dir, _no_actions)


def test_features_built_before_a_new_split_are_refused(tmp_path: Path) -> None:
    _built_with(tmp_path, _actions())
    FeatureView.open(tmp_path)
    ca.write_actions(_actions(SPLIT), tmp_path)
    with pytest.raises(StaleFeaturesError, match="qp features build"):
        FeatureView.open(tmp_path)
    build_features(tmp_path, _no_actions)
    FeatureView.open(tmp_path)


@pytest.mark.parametrize(
    "extra",
    [
        (date(2023, 6, 1), "dividend", ca.APPLIED, None),  # no price feature reads dividends
        (date(2023, 6, 1), "split_or_bonus", "inferred", 0.5),  # never applied
        (date(2023, 6, 1), "split", ca.REJECTED, 0.5),
        (date(2026, 6, 1), "split", ca.APPLIED, 0.5),  # holdout: not in the features
    ],
)
def test_a_new_row_that_changes_no_feature_does_not_make_them_stale(
    tmp_path: Path, extra: tuple[date, str, str, float | None]
) -> None:
    _built_with(tmp_path, _actions(SPLIT))
    ca.write_actions(_actions(SPLIT, extra), tmp_path)
    FeatureView.open(tmp_path)


def test_unstamped_features_are_refused_only_if_the_table_is_newer(tmp_path: Path) -> None:
    """A store built before the stamp existed: the file times are all there is to go by."""
    _built_with(tmp_path, _actions())
    (tmp_path / "features" / store_module.STAMP).unlink()
    FeatureView.open(tmp_path)
    table = tmp_path / "reference" / ca.TABLE_NAME
    later = table.stat().st_mtime + 3600
    os.utime(table, (later, later))
    with pytest.raises(StaleFeaturesError, match="qp features build"):
        FeatureView.open(tmp_path)


def test_the_build_stamps_the_actions_it_was_given_not_a_newer_file(tmp_path: Path) -> None:
    _built_with(tmp_path, _actions())
    ca.write_actions(_actions(SPLIT), tmp_path)
    build_features(tmp_path, _no_actions, actions=_actions())  # read before the table changed
    with pytest.raises(StaleFeaturesError):
        FeatureView.open(tmp_path)


def test_data_actions_says_when_the_stored_features_are_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert store_module.ACTIONS_TABLE.name == ca.TABLE_NAME
    _built_with(tmp_path, _actions())
    folder = tmp_path / "raw" / "corporate_actions" / "equity"
    folder.mkdir(parents=True)
    (folder / "CF-CA-equities-2023.csv").write_text(
        '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE"\n'
        '"AAA","Aaa Ltd","EQ","Annual General Meeting","10","01-Jun-2023"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    quiet = CliRunner().invoke(cli.app, ["data", "actions"])
    assert quiet.exit_code == 0, quiet.output
    assert "qp features build" not in quiet.output
    (folder / "CF-CA-equities-bonus.csv").write_text(
        '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE"\n'
        '"AAA","Aaa Ltd","EQ","Bonus 1:1","10","01-Jun-2023"\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(cli.app, ["data", "actions"])
    assert result.exit_code == 0, result.output
    assert "WARNING" in result.output
    assert "qp features build" in result.output


@pytest.mark.leakage
def test_price_windows_over_a_listed_demerger_are_null_and_earlier_ones_unchanged() -> None:
    """A 10% demerger is no jump by size, so only the filing can tell."""
    closes = _random_closes(300, 101)["S0"]
    closes[150:] = [c * 0.9 for c in closes[150:]]
    plain = _frame({"AAA": closes})
    marked = plain.with_columns((pl.col("date") == _days(300)[150]).alias("price_break"))
    before, after = compute_features(plain), compute_features(marked)
    day = _days(300)[150]
    assert _value(before, "AAA", day, "ret_1m") is not None
    assert _value(after, "AAA", day, "ret_1m") is None
    assert _value(after, "AAA", _days(300)[170], "ret_1m") is None
    assert _value(after, "AAA", _days(300)[171], "ret_1m") is not None
    assert _value(after, "AAA", _days(300)[170], "adv_20d") is not None
    earlier = pl.col("date") < day
    assert before.filter(earlier).equals(after.filter(earlier))


def test_a_new_listed_demerger_makes_the_stored_features_stale(tmp_path: Path) -> None:
    _built_with(tmp_path, _actions())
    ca.write_actions(_actions((date(2023, 6, 1), ca.DEMERGER, ca.LISTED, None)), tmp_path)
    with pytest.raises(StaleFeaturesError):
        FeatureView.open(tmp_path)


def test_the_cli_build_refuses_an_action_table_written_by_older_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has no demerger rows: a table of this feature version must not be built from it."""
    _, _, prices, history = _renamed(400, 200)
    _store(tmp_path, prices)
    table = tmp_path / "reference" / ca.TABLE_NAME
    table.parent.mkdir(parents=True)
    pl.DataFrame(schema=ca.ACTION_SCHEMA).write_parquet(table)  # as the old write_actions did
    master = tmp_path / "reference" / "security_master"
    master.mkdir(parents=True)
    history.write_parquet(master / "symbol_history.parquet")
    code, output = _features_build(monkeypatch, tmp_path)
    assert code == 1
    assert "qp data actions" in output
    assert not (tmp_path / "features").exists()


def test_an_old_feature_version_says_to_rebuild_the_actions_first(tmp_path: Path) -> None:
    table = compute_features(_frame(_random_closes(80, 91)))
    write_features(table.with_columns(pl.lit("v3").alias("version")), tmp_path)
    with pytest.raises(FeatureVersionError, match=r"qp data actions.*then `qp features build`"):
        FeatureView.open(tmp_path)


def test_stamped_features_without_their_action_table_are_refused(tmp_path: Path) -> None:
    _built_with(tmp_path, _actions(SPLIT))
    (tmp_path / "reference" / ca.TABLE_NAME).unlink()
    with pytest.raises(StaleFeaturesError, match="qp data actions"):
        FeatureView.open(tmp_path)


@pytest.mark.leakage
def test_the_real_build_leaves_price_features_out_across_a_listed_demerger(tmp_path: Path) -> None:
    """End to end: the stored demerger row, the adjustment, the build. 10% is no jump by size."""
    days, closes = _true_prices(300, date(2023, 1, 1), seed=103)
    closes[150:] = [c * 0.9 for c in closes[150:]]
    _store(tmp_path, _series_prices(days, closes, ["EQ"] * 300))
    table = _actions((days[150], ca.DEMERGER, ca.LISTED, None))
    ca.write_actions(table, tmp_path)
    build_features(tmp_path, lambda px: ca.adjusted_prices(px, table, days[-1], keep_key=True))
    built = _built(tmp_path)
    assert _value(built, "AAA", days[149], "ret_1m") is not None
    assert _value(built, "AAA", days[150], "ret_1m") is None
    assert _value(built, "AAA", days[150], "adv_20d") is not None


def test_writing_another_table_drops_the_stamp_of_the_old_one(tmp_path: Path) -> None:
    _built_with(tmp_path, _actions(SPLIT))
    stamp = tmp_path / "features" / store_module.STAMP
    assert stamp.is_file()
    write_features(compute_features(_frame(_random_closes(80, 104))), tmp_path)
    assert not stamp.exists()
