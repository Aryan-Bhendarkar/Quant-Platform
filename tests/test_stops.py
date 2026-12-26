"""The disaster stop (ADR 0007): 3 x ATR(20), clamped to 12-25%."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from qp.decision import stops
from qp.validation.costs import CONFIG_PATH

PRICE = st.floats(1, 1e5)


def test_defaults_match_the_repo_risk_limits() -> None:
    path = CONFIG_PATH.parent / "risk_limits.yaml"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))["disaster_stop"]
    assert (cfg["atr_days"], cfg["atr_multiple"], cfg["min_distance"], cfg["max_distance"]) == (
        stops.ATR_DAYS,
        stops.ATR_MULTIPLE,
        stops.MIN_DISTANCE,
        stops.MAX_DISTANCE,
    )


@pytest.mark.parametrize(("atr", "expected"), [(1.0, 88.0), (5.0, 85.0), (20.0, 75.0)])
def test_stop_is_clamped(atr: float, expected: float) -> None:
    assert stops.disaster_stop_price(100.0, atr) == pytest.approx(expected)


@given(price=PRICE, atr=st.floats(0, 1e5), more=st.floats(0, 1e4))
def test_stop_stays_in_its_band_and_widens_with_atr(price: float, atr: float, more: float) -> None:
    stop = stops.disaster_stop_price(price, atr)
    assert price * 0.75 * (1 - 1e-12) <= stop <= price * 0.88 * (1 + 1e-12)
    assert stops.disaster_stop_price(price, atr + more) <= stop + price * 1e-12


@pytest.mark.parametrize(("price", "atr"), [(0, 1), (-1, 1), (100, -1), (100, float("nan"))])
def test_bad_stop_input_raises(price: float, atr: float) -> None:
    with pytest.raises(ValueError):
        stops.disaster_stop_price(price, atr)


def _bars(n: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": [date(2024, 1, 1) + timedelta(days=i) for i in range(n)],
            "high": [102.0] * n,
            "low": [98.0] * n,
            "close": [100.0] * n,
        }
    )


def test_atr_needs_twenty_true_ranges() -> None:
    assert stops.average_true_range(_bars(20)) is None
    assert stops.average_true_range(_bars(21)) == pytest.approx(4.0)


def test_atr_counts_the_gap_from_the_previous_close() -> None:
    bars = _bars(21).with_columns(
        pl.when(pl.col("date") == date(2024, 1, 21)).then(120.0).otherwise("high").alias("high"),
        pl.when(pl.col("date") == date(2024, 1, 21)).then(118.0).otherwise("low").alias("low"),
    )
    assert stops.average_true_range(bars) == pytest.approx((19 * 4 + 20) / 20)


@pytest.mark.parametrize(
    ("day_open", "low", "expected"),
    [(95.0, 90.0, None), (95.0, 88.0, 88.0), (95.0, 80.0, 88.0), (84.0, 80.0, 84.0)],
)
def test_stop_fill(day_open: float, low: float, expected: float | None) -> None:
    assert stops.stop_fill_price(day_open, low, 88.0) == expected


BAD = [0.0, -1.0, float("nan"), float("inf"), None]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("column", ["high", "low", "close"])
@pytest.mark.parametrize("row", [0, 10, 20])
def test_atr_rejects_a_bad_bar(bad: float | None, column: str, row: int) -> None:
    day = date(2024, 1, 1) + timedelta(days=row)
    bars = _bars(21).with_columns(
        pl.when(pl.col("date") == day)
        .then(pl.lit(bad, dtype=pl.Float64))
        .otherwise(column)
        .alias(column)
    )
    with pytest.raises(ValueError, match="bar"):
        stops.average_true_range(bars)


def test_atr_rejects_a_high_below_the_low_and_repeated_dates() -> None:
    swapped = _bars(21).rename({"high": "low", "low": "high"})
    with pytest.raises(ValueError, match="bar"):
        stops.average_true_range(swapped)
    with pytest.raises(ValueError, match="bar"):
        stops.average_true_range(pl.concat([_bars(21), _bars(21)]))


def test_atr_ignores_a_bad_bar_older_than_it_uses() -> None:
    bars = _bars(22).with_columns(
        pl.when(pl.col("date") == date(2024, 1, 1)).then(0.0).otherwise("low").alias("low")
    )
    assert stops.average_true_range(bars) == pytest.approx(4.0)


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("position", [0, 1, 2])
def test_stop_fill_rejects_a_bad_bar_or_stop(bad: float | None, position: int) -> None:
    args: list[float | None] = [95.0, 90.0, 88.0]
    args[position] = bad
    with pytest.raises(ValueError):
        stops.stop_fill_price(*args)  # type: ignore[arg-type]


def test_stop_fill_rejects_a_low_above_the_open() -> None:
    with pytest.raises(ValueError):
        stops.stop_fill_price(80.0, 90.0, 85.0)


@pytest.mark.parametrize("bad", BAD)
def test_stop_price_rejects_a_bad_entry(bad: float | None) -> None:
    with pytest.raises(ValueError):
        stops.disaster_stop_price(bad, 1.0)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "settings",
    [
        {"max_distance": 1.0},
        {"min_distance": 0.0},
        {"min_distance": 0.3},
        {"atr_multiple": float("nan")},
        {"atr_multiple": -3.0},
        {"max_distance": float("nan")},
    ],
)
def test_stop_price_rejects_bad_settings(settings: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        stops.disaster_stop_price(100.0, 1.0, **settings)
