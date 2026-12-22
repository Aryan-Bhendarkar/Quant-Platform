"""Portfolio construction (P1-07): caps, vol target, turnover, band, tax hold, leakage."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.decision.portfolio import (
    Holding,
    Portfolio,
    PortfolioConfig,
    construct,
    ewma_covariance,
    long_term_from,
    round_trip_cost_fraction,
)
from qp.features.compute import known_after
from qp.strategies.base import SIGNAL_SCHEMA
from qp.validation import costs

START = date(2023, 1, 2)
DAYS = 150
LAST = START + timedelta(days=DAYS - 1)
ASOF = known_after(LAST)
TRADE = LAST + timedelta(days=1)
EPS = 1e-9
SECTORS = ["IT", "BANK", "AUTO", "PHARMA", "FMCG"]
NAMES = [f"S{i:02d}" for i in range(25)]
SPREAD = {name: SECTORS[i % 5] for i, name in enumerate(NAMES)}


def _prices(
    symbols: list[str], daily_vol: float = 0.01, seed: int = 1, days: int = DAYS
) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0, daily_vol, size=(days, len(symbols)))
    closes = 100 * np.cumprod(1 + rets, axis=0)
    dates = [START + timedelta(days=i) for i in range(days)]
    return pl.DataFrame(
        {
            "symbol": [s for s in symbols for _ in dates],
            "date": dates * len(symbols),
            "adj_close": closes.T.reshape(-1),
        }
    )


def _signals(symbols: list[str], confidence: float = 1.0) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": symbols,
            "score": [1.0] * len(symbols),
            "confidence": [confidence] * len(symbols),
        },
        schema=SIGNAL_SCHEMA,
    )


def _build(
    signals: pl.DataFrame | None = None,
    prices: pl.DataFrame | None = None,
    sectors: Mapping[str, str | None] | None = None,
    holdings: Mapping[str, Holding] | None = None,
    **kwargs: Any,
) -> Portfolio:
    return construct(
        kwargs.pop("asof", ASOF),
        kwargs.pop("trade_date", TRADE),
        _signals(NAMES) if signals is None else signals,
        _prices(NAMES) if prices is None else prices,
        SPREAD if sectors is None else sectors,
        holdings,
        **kwargs,
    )


def _sector_totals(weights: Mapping[str, float], sectors: Mapping[str, str | None]) -> float:
    """The worst case any one sector can reach: its names plus every unknown name."""
    unknown = sum(w for s, w in weights.items() if not sectors.get(s))
    known: dict[str, float] = {}
    for symbol, weight in weights.items():
        sector = sectors.get(symbol)
        if sector:
            known[sector] = known.get(sector, 0.0) + weight
    return max([*known.values(), 0.0]) + unknown


FREE = PortfolioConfig(max_turnover=10.0)


def _held(weight: float, days_ago: int = 100, ret: float = 0.1) -> Holding:
    return Holding(weight, TRADE - timedelta(days=days_ago), ret)


# -- config -------------------------------------------------------------------


def test_defaults_match_the_repo_risk_limits() -> None:
    assert PortfolioConfig.load() == PortfolioConfig()


# -- caps and sums ------------------------------------------------------------


@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_weights_never_break_a_cap(data: st.DataObject) -> None:
    n = data.draw(st.integers(1, 25))
    names = NAMES[:n]
    sectors = {s: data.draw(st.sampled_from([*SECTORS[:3], None])) for s in NAMES}
    confidences = data.draw(st.lists(st.floats(0, 1), min_size=n, max_size=n))
    signals = pl.DataFrame(
        {"symbol": names, "score": [1.0] * n, "confidence": confidences}, schema=SIGNAL_SCHEMA
    )
    held = data.draw(st.dictionaries(st.sampled_from(NAMES), st.floats(0, 0.5), max_size=8))
    total = sum(held.values())
    holdings = {
        s: _held(
            w / max(total, 1.0),
            days_ago=data.draw(st.sampled_from([10, 340, 500])),
            ret=data.draw(st.sampled_from([-0.2, 0.2])),
        )
        for s, w in held.items()
    }
    budget = data.draw(st.sampled_from([0.3, 0.6, 1.0]))
    vol = data.draw(st.sampled_from([0.002, 0.02, 0.06]))
    exits = data.draw(st.frozensets(st.sampled_from(NAMES), max_size=3))

    out = _build(
        signals,
        _prices(NAMES, vol),
        sectors,
        holdings,
        budget=budget,
        hard_exits=exits,
    )

    assert all(0 < w <= 0.10 + EPS for w in out.weights.values())
    assert sum(out.weights.values()) <= budget + EPS
    assert _sector_totals(out.weights, sectors) <= 0.30 + EPS
    assert out.ex_ante_vol <= 0.15 + EPS
    assert not set(out.weights) & exits


def test_quiet_market_is_never_levered() -> None:
    out = _build(prices=_prices(NAMES, 0.0005), config=FREE)
    assert sum(out.weights.values()) <= 1.0 + EPS
    assert out.ex_ante_vol < 0.15


def test_volatile_market_is_scaled_to_the_target() -> None:
    out = _build(prices=_prices(NAMES, 0.08), config=FREE)
    assert out.ex_ante_vol == pytest.approx(0.15, rel=1e-6)
    assert sum(out.weights.values()) < 1.0


def test_calmer_names_get_more_weight() -> None:
    prices = pl.concat([_prices(NAMES[:1], 0.005), _prices(NAMES[1:], 0.02, seed=2)])
    out = _build(prices=prices, config=FREE)
    assert out.weights[NAMES[0]] > out.weights[NAMES[1]]


def test_momentum_sleeve_holds_at_least_fifteen() -> None:
    out = _build(config=FREE)
    assert len(out.weights) >= 15
    assert not out.warnings


def test_too_few_candidates_means_no_new_buys() -> None:
    out = _build(_signals(NAMES[:10]), config=FREE)
    assert out.weights == {}
    assert "too_few_candidates" in out.warnings


def test_names_without_enough_history_are_not_bought() -> None:
    prices = pl.concat([_prices(NAMES[1:]), _prices(NAMES[:1]).tail(20)])
    out = _build(prices=prices, config=FREE)
    assert NAMES[0] not in out.weights


def test_no_signals_means_no_view_not_sell_all() -> None:
    holdings = {s: _held(0.02) for s in NAMES[:20]}
    out = _build(_signals([]), holdings=holdings)
    assert out.weights == pytest.approx({s: 0.02 for s in NAMES[:20]})


def test_all_unknown_sectors_share_one_sector_cap() -> None:
    out = _build(sectors={}, config=FREE)
    assert sum(out.weights.values()) <= 0.30 + EPS
    assert "unknown_sector" in out.warnings


def test_bad_input_raises() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        _build(_signals([NAMES[0], NAMES[0]]))
    with pytest.raises(ValueError, match="weight"):
        _build(holdings={NAMES[0]: _held(-0.1)})
    with pytest.raises(ValueError, match="budget"):
        _build(budget=1.2)


# -- turnover -----------------------------------------------------------------


def test_turnover_is_limited() -> None:
    out = _build()
    assert out.turnover == pytest.approx(0.25)
    assert len(out.weights) >= 15


def test_hard_exit_is_not_held_back_by_turnover() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    exits = frozenset(NAMES[:10])
    out = _build(holdings=holdings, hard_exits=exits)
    assert not exits & set(out.weights)
    assert out.turnover >= 0.40 - EPS


# -- no-trade band ------------------------------------------------------------


def test_trade_skipped_when_gain_is_below_cost() -> None:
    holdings = {s: _held(0.02) for s in NAMES}
    gain = {s: 0.001 for s in NAMES}
    out = _build(holdings=holdings, expected_gain=gain, round_trip_cost=0.006, config=FREE)
    assert out.trades == {}


def test_trade_made_when_gain_beats_cost() -> None:
    holdings = {s: _held(0.02) for s in NAMES}
    gain = {s: 0.05 for s in NAMES}
    out = _build(holdings=holdings, expected_gain=gain, round_trip_cost=0.006, config=FREE)
    assert out.trades


def test_tiny_resize_without_a_gain_estimate_is_skipped() -> None:
    first = _build(config=FREE)
    holdings = {s: _held(w - 0.001) for s, w in first.weights.items()}
    out = _build(holdings=holdings, config=PortfolioConfig(max_turnover=10.0, target_vol=1.0))
    assert out.trades == {}


def test_cost_fraction_includes_slippage_and_punishes_small_trades() -> None:
    small = round_trip_cost_fraction(Decimal("2000"), Decimal("100"), date(2024, 6, 3))
    large = round_trip_cost_fraction(Decimal("100000"), Decimal("100"), date(2024, 6, 3))
    assert small > large > 2 * 0.0015


# -- tax-aware hold -----------------------------------------------------------


@pytest.mark.parametrize(
    ("days_ago", "ret", "hard", "kept"),
    [
        (340, 0.3, False, True),
        (340, -0.1, False, False),  # a short-term loss is worth taking
        (300, 0.3, False, False),  # not within 30 days
        (500, 0.3, False, False),  # already long-term
        (340, 0.3, True, False),  # hard exit wins
    ],
)
def test_tax_hold(days_ago: int, ret: float, hard: bool, kept: bool) -> None:
    out = _build(
        _signals(NAMES[1:]),
        holdings={NAMES[0]: _held(0.05, days_ago, ret)},
        hard_exits=frozenset([NAMES[0]]) if hard else frozenset(),
        config=FREE,
    )
    assert (NAMES[0] in out.weights) is kept
    if kept:
        assert out.weights[NAMES[0]] == pytest.approx(0.05)
        assert "tax_hold" in out.reasons[NAMES[0]]


def test_stock_cap_overrides_tax_hold() -> None:
    out = _build(_signals(NAMES[1:]), holdings={NAMES[0]: _held(0.14, 340)}, config=FREE)
    assert out.weights[NAMES[0]] <= 0.10 + EPS


@given(day=st.dates(date(2005, 1, 1), date(2030, 12, 31)))
def test_long_term_date_agrees_with_the_cost_model(day: date) -> None:
    cfg = costs.CostsConfig.load()
    first = long_term_from(day)

    def is_long(sell: date) -> bool:
        trade = costs.Trade("X", day, sell, 1, Decimal(1), Decimal(2), "share")
        return costs._is_long_term(trade, cfg)

    assert is_long(first)
    assert not is_long(first - timedelta(days=1))


def test_losing_position_is_not_averaged_down() -> None:
    out = _build(holdings={NAMES[0]: _held(0.01, ret=-0.1)}, config=FREE)
    assert out.weights[NAMES[0]] == pytest.approx(0.01)
    assert "no_averaging_down" in out.reasons[NAMES[0]]


# -- covariance and leakage ---------------------------------------------------


def test_ewma_weights_recent_days_more() -> None:
    calm = _prices(["A"], 0.001)
    last = calm["adj_close"][-21]
    shocks = np.cumprod(1 + np.array([0.05, -0.05] * 10)) * last
    recent = calm.with_columns(
        pl.Series("adj_close", np.concatenate([calm["adj_close"][:-20].to_numpy(), shocks]))
    )
    early = calm.with_columns(
        pl.Series(
            "adj_close",
            np.concatenate(
                [calm["adj_close"][:20].to_numpy(), shocks, calm["adj_close"][40:].to_numpy()]
            ),
        )
    )
    _, hot = ewma_covariance(recent, ["A"], ASOF, PortfolioConfig())
    _, old = ewma_covariance(early, ["A"], ASOF, PortfolioConfig())
    assert hot[0, 0] > old[0, 0]


@pytest.mark.leakage
@pytest.mark.parametrize("cut", [80, 110, 149])
def test_truncating_and_poisoning_the_future_changes_nothing(cut: int) -> None:
    full = _prices(NAMES, 0.02)
    day = START + timedelta(days=cut)
    asof = known_after(day)
    past = full.filter(pl.col("date") <= day)
    poisoned = full.with_columns(
        pl.when(pl.col("date") > day)
        .then(pl.col("adj_close") * 1000)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    runs = [
        _build(prices=p, asof=asof, trade_date=day + timedelta(days=1), config=FREE)
        for p in (past, full, poisoned)
    ]
    assert runs[0] == runs[1] == runs[2]


@pytest.mark.leakage
def test_todays_close_is_unseen_before_it_is_known() -> None:
    full = _prices(NAMES, 0.02)
    early = known_after(LAST) - timedelta(minutes=1)
    moved = full.with_columns(
        pl.when(pl.col("date") == LAST)
        .then(pl.col("adj_close") * 3)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    a = _build(prices=full, asof=early, trade_date=LAST, config=FREE)
    b = _build(prices=moved, asof=early, trade_date=LAST, config=FREE)
    assert a == b
