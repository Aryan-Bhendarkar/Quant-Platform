"""Portfolio construction (P1-07): caps, vol target, turnover, band, tax hold, leakage."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.data.calendar import IST
from qp.decision.portfolio import (
    VALIDATION_FILE,
    VOL_FLOOR,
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
from qp.strategies.index_trend_filter import IndexTrendFilter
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


def _last_session(asof: datetime) -> date:
    """The last completed session at `asof`: in these tests every day is a session."""
    day = asof.astimezone(IST).date()
    return day if known_after(day) <= asof else day - timedelta(days=1)


def _build(
    signals: pl.DataFrame | None = None,
    prices: pl.DataFrame | None = None,
    sectors: Mapping[str, str | None] | None = None,
    holdings: Mapping[str, Holding] | None = None,
    **kwargs: Any,
) -> Portfolio:
    asof = kwargs.pop("asof", ASOF)
    kwargs.setdefault("last_session", _last_session(asof))
    return construct(
        asof,
        kwargs.pop("trade_date", asof.astimezone(IST).date() + timedelta(days=1)),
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
SAFE = "LIQUIDBEES"


def _with_safe(prices: pl.DataFrame, days: int = DAYS) -> pl.DataFrame:
    """`prices` plus a safe ETF whose price never moves."""
    flat = pl.DataFrame(
        {
            "symbol": [SAFE] * days,
            "date": [START + timedelta(days=i) for i in range(days)],
            "adj_close": [1000.0] * days,
        }
    )
    return pl.concat([prices, flat])


def _after(out: Portfolio) -> dict[str, Holding]:
    """The book once `out`'s trades have filled."""
    return {s: _held(w) for s, w in out.weights.items()}


def _defensive(holdings: Mapping[str, Holding] | None, **kwargs: Any) -> Portfolio:
    kwargs.setdefault("prices", _with_safe(_prices(NAMES)))
    return _build(_signals([SAFE]), holdings=holdings, **kwargs)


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
    safe = data.draw(st.floats(0, 1))
    if safe > 0:
        holdings = {
            s: _held(h.weight * (1 - safe), ret=h.unrealised_return) for s, h in holdings.items()
        }
        holdings[SAFE] = _held(safe)
    budget = data.draw(st.sampled_from([0.3, 0.6, 1.0]))
    vol = data.draw(st.sampled_from([0.002, 0.02, 0.06]))
    exits = data.draw(st.frozensets(st.sampled_from(NAMES), max_size=3))

    out = _build(
        signals,
        _with_safe(_prices(NAMES, vol)),
        sectors,
        holdings,
        budget=budget,
        hard_exits=exits,
    )

    stocks = {s: w for s, w in out.weights.items() if s != SAFE}
    assert all(0 < w <= 0.10 + EPS for w in stocks.values())
    assert sum(out.weights.values()) <= budget + EPS
    assert _sector_totals(stocks, sectors) <= 0.30 + EPS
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
    day = date(2024, 6, 3)
    small = round_trip_cost_fraction("INFY", Decimal("2000"), Decimal("100"), day)
    large = round_trip_cost_fraction("INFY", Decimal("100000"), Decimal("100"), day)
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
    a = _build(prices=full, asof=early, trade_date=TRADE, config=FREE)
    b = _build(prices=moved, asof=early, trade_date=TRADE, config=FREE)
    assert a == b


# -- defensive mode -----------------------------------------------------------


def test_safe_etf_is_the_strategies_defensive_symbol() -> None:
    assert PortfolioConfig.load().safe_etf == "LIQUIDBEES"
    assert PortfolioConfig.load().safe_etf == IndexTrendFilter().risk_off


def test_defensive_ends_in_the_safe_etf_within_the_turnover_limit() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    stocks = 1.0
    for _ in range(8):
        out = _defensive(holdings)
        assert out.turnover <= 0.25 + EPS
        assert "defensive" in out.warnings
        now = sum(w for s, w in out.weights.items() if s != SAFE)
        assert now <= stocks + EPS
        stocks, holdings = now, _after(out)
    assert out.weights == pytest.approx({SAFE: 1.0})
    assert _defensive(holdings).trades == {}


def test_defensive_sells_stocks_before_buying_the_safe_etf() -> None:
    out = _defensive({s: _held(0.04) for s in NAMES})
    assert SAFE not in out.weights
    assert sum(out.weights.values()) == pytest.approx(0.75)


def test_defensive_overrides_tax_hold_and_no_trade_band() -> None:
    holdings = {NAMES[0]: _held(0.05, 340, 0.3)}
    gain = {NAMES[0]: 0.0}
    out = _defensive(holdings, expected_gain=gain, round_trip_cost=0.01)
    assert out.weights == pytest.approx({SAFE: 0.20})  # 5% sold, 20% left of the limit
    assert "tax_hold" not in out.reasons[NAMES[0]]


def test_defensive_needs_a_fresh_safe_etf_price() -> None:
    stale = _with_safe(_prices(NAMES), days=DAYS - 1)
    out = _defensive({NAMES[0]: _held(0.05)}, prices=stale)
    assert out.weights == {}


def test_defensive_hard_exits_are_not_held_back() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    out = _defensive(holdings, hard_exits=frozenset(NAMES[:10]))
    assert not set(NAMES[:10]) & set(out.weights)
    assert out.turnover == pytest.approx(0.40)


def test_no_signal_keeps_a_safe_etf_book() -> None:
    for signals in (_signals([]), _signals(NAMES[:10])):
        out = _build(signals, _with_safe(_prices(NAMES)), holdings={SAFE: _held(1.0)})
        assert out.trades == {}
        assert out.weights == {SAFE: 1.0}


def test_leaving_defensive_uses_the_turnover_limit() -> None:
    prices = _with_safe(_prices(NAMES))
    holdings = {SAFE: _held(1.0)}
    for _ in range(8):
        out = _build(prices=prices, holdings=holdings)
        assert out.turnover <= 0.25 + EPS
        holdings = _after(out)
    assert SAFE not in holdings
    assert len(holdings) >= 15


def test_safe_etf_is_not_averaged_down_protected() -> None:
    out = _defensive({SAFE: _held(0.5, ret=-0.1)})
    assert out.weights == pytest.approx({SAFE: 0.75})


# -- bad inputs ---------------------------------------------------------------


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), None])
def test_bad_prices_are_rejected(bad: float | None) -> None:
    prices = _prices(NAMES).with_columns(
        pl.when((pl.col("symbol") == NAMES[0]) & (pl.col("date") == LAST))
        .then(pl.lit(bad, dtype=pl.Float64))
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    with pytest.raises(ValueError, match="price"):
        _build(prices=prices, holdings={NAMES[0]: _held(0.05)})


def test_non_finite_covariance_raises() -> None:
    prices = _prices(["A"]).with_columns(
        pl.when(pl.col("date") == LAST)
        .then(1e300)
        .when(pl.col("date") == LAST - timedelta(days=1))
        .then(1e-300)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    with pytest.raises(ValueError, match="covariance"):
        ewma_covariance(prices, ["A"], ASOF, PortfolioConfig())


def test_stale_prices_make_no_trades() -> None:
    holdings = {NAMES[0]: _held(0.5)}
    late = ASOF + timedelta(days=11)
    out = _build(holdings=holdings, asof=late, hard_exits=frozenset([NAMES[0]]))
    assert out.trades == {}
    assert out.weights == {NAMES[0]: 0.5}
    assert "stale_prices" in out.warnings
    shut = _build(asof=ASOF + timedelta(days=10), last_session=LAST)  # a long closure
    assert "stale_prices" not in shut.warnings


def test_non_finite_estimates_raise() -> None:
    nan = float("nan")
    with pytest.raises(ValueError, match="unrealised_return"):
        _build(holdings={NAMES[0]: _held(0.05, ret=nan)})
    with pytest.raises(ValueError, match="expected_gain"):
        _build(expected_gain={NAMES[0]: nan}, round_trip_cost=0.01)
    with pytest.raises(ValueError, match="round_trip_cost"):
        _build(expected_gain={NAMES[0]: 0.1}, round_trip_cost=nan)
    with pytest.raises(ValueError, match="round_trip_cost"):
        _build(expected_gain={NAMES[0]: 0.1}, round_trip_cost={NAMES[0]: nan})


def test_expected_gain_needs_a_round_trip_cost() -> None:
    with pytest.raises(ValueError, match="round_trip_cost"):
        _build(expected_gain={NAMES[0]: 0.1})
    with pytest.raises(ValueError, match="round_trip_cost"):
        _build(expected_gain={NAMES[0]: 0.1}, round_trip_cost={})


def test_default_config_is_loaded_from_the_risk_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    tight = PortfolioConfig(max_turnover=0.10)
    monkeypatch.setattr(PortfolioConfig, "load", classmethod(lambda cls: tight))
    assert _build().turnover == pytest.approx(0.10)


def test_etf_round_trip_is_priced_as_a_fund_unit() -> None:
    day, value, price = date(2024, 6, 3), Decimal("100000"), Decimal("100")
    etf = round_trip_cost_fraction(SAFE, value, price, day)
    assert etf < round_trip_cost_fraction("INFY", value, price, day)


# -- dust trims ---------------------------------------------------------------


def test_a_tiny_resize_down_is_not_traded() -> None:
    target = _build(config=FREE).weights
    holdings = {s: _held(w) for s, w in target.items()}
    holdings[NAMES[0]] = _held(target[NAMES[0]] + 0.0005)
    holdings[NAMES[1]] = _held(target[NAMES[1]] - 0.0005, ret=-0.1)  # not bought back
    gain = {s: 1.0 for s in NAMES}
    out = _build(holdings=holdings, expected_gain=gain, round_trip_cost=0.0, config=FREE)
    assert NAMES[0] not in out.trades


def test_a_volatility_trim_of_a_held_book_leaves_room_to_drift() -> None:
    prices = _prices(NAMES, 0.02)
    holdings = {s: _held(0.04) for s in NAMES}
    loose = PortfolioConfig(target_vol=9)
    vol = _build(_signals([]), prices, holdings=holdings, config=loose).ex_ante_vol
    config = PortfolioConfig(target_vol=vol - 0.0002)
    out = _build(_signals([]), prices, holdings=holdings, config=config)
    assert out.ex_ante_vol == pytest.approx(config.target_vol - 0.0025, abs=1e-6)
    drifted = {s: _held(w * 1.01) for s, w in out.weights.items()}
    assert _build(_signals([]), prices, holdings=drifted, config=config).trades == {}


def test_a_drifted_stock_is_trimmed_below_the_cap_once() -> None:
    out = _build(_signals([]), holdings={NAMES[0]: _held(0.1002)})
    assert out.weights[NAMES[0]] == pytest.approx(0.099)
    again = _build(_signals([]), holdings={NAMES[0]: _held(0.0998)})
    assert again.trades == {}


def test_a_drifted_sector_is_trimmed_below_the_cap() -> None:
    same = [s for s in NAMES if SPREAD[s] == "IT"][:4]
    out = _build(_signals([]), holdings={s: _held(0.0752) for s in same})
    assert sum(out.weights.values()) == pytest.approx(0.299)


# -- the turnover limit when rules block sells --------------------------------

MANY = [f"S{i:02d}" for i in range(40)]
MANY_SECTORS = {name: SECTORS[i % 5] for i, name in enumerate(MANY)}


def _many(holdings: Mapping[str, Holding], signals: pl.DataFrame, **kwargs: Any) -> Portfolio:
    kwargs.setdefault("prices", _with_safe(_prices(MANY)))
    return _build(signals, sectors=MANY_SECTORS, holdings=holdings, **kwargs)


def test_tax_held_names_do_not_push_turnover_over_the_limit() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    holdings.update({s: _held(0.04, 340, 0.3) for s in MANY[:10]})
    out = _many(holdings, _signals(MANY[10:35]))
    assert out.turnover <= 0.25 + EPS
    for symbol in MANY[:10]:
        assert out.weights[symbol] == pytest.approx(0.04, abs=EPS)


def test_names_not_worth_selling_are_not_sold_to_fund_new_ones() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    gain = {**{s: 0.0 for s in MANY[:25]}, **{s: 0.05 for s in MANY[25:]}}
    out = _many(holdings, _signals(MANY[25:]), expected_gain=gain, round_trip_cost=0.01)
    assert out.trades == {}


def test_a_safe_etf_not_worth_selling_is_not_sold() -> None:
    out = _many(
        {SAFE: _held(1.0)}, _signals(MANY[:25]), expected_gain={SAFE: 0.0}, round_trip_cost=0.01
    )
    assert out.trades == {}


def _legal_book(
    raw: Mapping[str, float], budget: float, prices: pl.DataFrame
) -> dict[str, Holding]:
    """`raw` scaled until it is inside the stock, sector, budget and volatility limits."""
    stocks = {s: w for s, w in raw.items() if s != SAFE}
    scale = min(
        1.0,
        0.30 / max(_sector_totals(stocks, MANY_SECTORS), 0.30),
        budget / max(sum(raw.values()), budget),
    )
    book = {s: _held(w * scale) for s, w in raw.items() if w * scale > 1e-6}
    loose = PortfolioConfig(target_vol=9)
    seen = _many(book, _signals([]), prices=prices, budget=budget, config=loose)
    assert seen.trades == {}
    scale = min(1.0, 0.15 / max(seen.ex_ante_vol, 0.15)) * (1 - 1e-9)
    return {s: _held(h.weight * scale) for s, h in book.items()}


@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_a_legal_book_never_trades_more_than_the_turnover_limit(data: st.DataObject) -> None:
    budget = data.draw(st.sampled_from([0.6, 1.0]))
    prices = _with_safe(_prices(MANY, data.draw(st.sampled_from([0.005, 0.02, 0.05]))))
    raw = data.draw(
        st.dictionaries(st.sampled_from(MANY), st.floats(0.01, 0.10), min_size=0, max_size=30)
    )
    safe = data.draw(st.sampled_from([0.0, 0.0, 0.2, 1.0]))
    if safe:
        raw = {**{s: w * (1 - safe) for s, w in raw.items()}, SAFE: safe}
    holdings = {
        s: _held(
            h.weight,
            days_ago=data.draw(st.sampled_from([10, 340, 500])),
            ret=data.draw(st.sampled_from([-0.2, 0.2])),
        )
        for s, h in _legal_book(raw, budget, prices).items()
    }
    if data.draw(st.booleans()):
        first = data.draw(st.integers(0, 20))
        signals = _signals(MANY[first : first + data.draw(st.integers(10, 25))])
    else:
        signals = _signals([SAFE])
    gain = None
    if data.draw(st.booleans()):
        gain = {s: data.draw(st.sampled_from([0.0, 0.05])) for s in [*MANY, SAFE]}
    config = PortfolioConfig(max_turnover=data.draw(st.sampled_from([0.05, 0.25, 1.0])))

    out = _many(
        holdings,
        signals,
        prices=prices,
        budget=budget,
        config=config,
        expected_gain=gain,
        round_trip_cost=None if gain is None else 0.01,
    )

    assert out.turnover <= config.max_turnover + EPS
    for symbol, held in holdings.items():
        if {"tax_hold", "no_trade_band"} & set(out.reasons.get(symbol, ())):
            assert out.weights.get(symbol, 0.0) >= held.weight - EPS


def test_a_hard_exit_blocked_by_stale_prices_is_recorded() -> None:
    out = _build(
        holdings={NAMES[0]: _held(0.05)},
        asof=ASOF + timedelta(days=11),
        hard_exits=frozenset([NAMES[0]]),
    )
    assert out.reasons == {NAMES[0]: ("hard_exit_blocked_stale_prices",)}


# -- held names without a fresh price -----------------------------------------


def _drop_last(prices: pl.DataFrame, symbols: list[str], sessions: int = 1) -> pl.DataFrame:
    """`prices` without the last `sessions` sessions of `symbols`."""
    gone = pl.col("symbol").is_in(symbols) & (pl.col("date") > LAST - timedelta(days=sessions))
    return prices.filter(~gone)


@pytest.mark.parametrize("sessions", [1, 30, 120, DAYS])
@pytest.mark.parametrize("wanted", [True, False])
@pytest.mark.parametrize("days_ago", [100, 340])
def test_a_held_name_without_a_fresh_price_is_not_traded(
    sessions: int, wanted: bool, days_ago: int
) -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]} | {MANY[0]: _held(0.04, days_ago)}
    prices = _drop_last(_with_safe(_prices(MANY)), [MANY[0]], sessions)
    out = _many(holdings, _signals(MANY[0 if wanted else 1 : 35]), prices=prices)
    assert out.weights[MANY[0]] == 0.04
    assert MANY[0] not in out.trades
    assert out.reasons[MANY[0]] == ("no_fresh_price",)
    assert "no_fresh_price" in out.warnings
    assert out.trades  # the rest of the book still trades
    assert out.turnover <= 0.25 + EPS


def test_a_held_name_with_no_history_does_not_force_the_others_out() -> None:
    prices = _with_safe(_prices(MANY, 0.05))
    holdings = _legal_book({s: 0.04 for s in MANY[:25]}, 1.0, prices)
    holdings = {s: _held(h.weight, 340) for s, h in holdings.items()}
    gone = prices.filter(pl.col("symbol") != MANY[0])
    out = _many(holdings, _signals([]), prices=gone)
    assert out.trades == {}
    # it still counts, at the fallback, in the reported risk
    assert out.ex_ante_vol > 0.15


def test_an_unpriced_name_leaves_no_room_for_buys_over_the_target() -> None:
    prices = _with_safe(_prices(MANY, 0.05)).filter(pl.col("symbol") != MANY[0])
    out = _many({MANY[0]: _held(0.08)}, _signals(MANY[1:26]), prices=prices, config=FREE)
    assert len(out.weights) == 26
    assert out.ex_ante_vol == pytest.approx(0.15, abs=1e-6)


def test_an_unpriced_name_over_its_cap_is_not_sold() -> None:
    holdings = {s: _held(0.03) for s in NAMES} | {NAMES[0]: _held(0.12)}
    out = _build(_signals([]), _drop_last(_prices(NAMES), [NAMES[0]]), holdings=holdings)
    assert out.trades == {}


def test_a_suspended_hard_exit_waits_and_the_others_are_sold() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _drop_last(_prices(NAMES), [NAMES[0]], 30)
    out = _build(prices=prices, holdings=holdings, hard_exits=frozenset(NAMES[:2]))
    assert out.weights[NAMES[0]] == 0.04
    assert out.reasons[NAMES[0]] == ("hard_exit_blocked_stale_prices",)
    assert NAMES[1] not in out.weights


@pytest.mark.parametrize(("missing", "halted"), [(5, False), (6, True)])
def test_a_book_mostly_without_fresh_prices_only_sells_priced_exits(
    missing: int, halted: bool
) -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _drop_last(_with_safe(_prices(NAMES)), NAMES[:missing])
    exits = frozenset({NAMES[0], NAMES[24]})
    for signals in (_signals(NAMES), _signals([SAFE])):
        out = _build(signals, prices, holdings=holdings, hard_exits=exits)
        assert ("unpriced_book" in out.warnings) is halted
        assert NAMES[24] not in out.weights
        assert out.reasons[NAMES[0]] == ("hard_exit_blocked_stale_prices",)
        assert out.reasons[NAMES[1]] == ("no_fresh_price",)
        assert out.reasons[NAMES[24]] == ("hard_exit",)
        assert all(out.weights[s] == 0.04 for s in NAMES[:missing])
        assert not halted or all(t < 0 for t in out.trades.values())


def test_a_halted_book_trades_nothing_but_the_priced_hard_exit() -> None:
    holdings = {s: _held(0.04) for s in NAMES} | {NAMES[10]: _held(0.14)}  # over its cap
    prices = _drop_last(_prices(NAMES), NAMES[:8])
    out = _build(prices=prices, holdings=holdings, hard_exits=frozenset([NAMES[24]]))
    assert "unpriced_book" in out.warnings
    assert out.trades == pytest.approx({NAMES[24]: -0.04})


def test_a_halted_book_still_sells_in_defensive_mode_but_buys_nothing() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    out = _defensive(holdings, prices=_drop_last(_with_safe(_prices(NAMES)), NAMES[:8]))
    assert {"unpriced_book", "defensive"} <= set(out.warnings)
    assert SAFE not in out.weights
    assert out.turnover == pytest.approx(0.25)
    assert all(t < 0 for t in out.trades.values())
    assert all(out.weights[s] == 0.04 for s in NAMES[:8])


@pytest.mark.parametrize("sessions", [1, 10, 11, DAYS])
def test_the_halt_never_lifts_by_the_passage_of_time(sessions: int) -> None:
    holdings = {s: _held(0.02) for s in NAMES}  # half in cash: room to buy
    gone = NAMES[:8]
    out = _build(prices=_drop_last(_prices(NAMES), gone, sessions), holdings=holdings)
    assert "unpriced_book" in out.warnings
    assert out.trades == {}
    reported = {w for w in out.warnings if w.startswith("long_unpriced:")}
    assert reported == ({f"long_unpriced:{s}" for s in gone} if sessions > 10 else set())


@pytest.mark.parametrize("sessions", [1, DAYS])
def test_names_the_caller_knows_are_delisted_do_not_halt_the_book(sessions: int) -> None:
    holdings = {s: _held(0.02) for s in NAMES}
    gone = NAMES[:8]
    prices = _drop_last(_prices(NAMES), gone, sessions)
    out = _build(prices=prices, holdings=holdings, delisted=frozenset(gone))
    assert "unpriced_book" not in out.warnings
    assert out.trades
    assert not set(gone) & set(out.trades)


def test_delisted_names_are_left_out_of_the_halt_share() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _drop_last(_prices(NAMES), NAMES[:10], 30)
    # 4 of the 15 live names is 27% of the live book, but only 16% of the whole one
    out = _build(
        prices=_drop_last(prices, NAMES[10:14]),
        holdings=holdings,
        delisted=frozenset(NAMES[:10]),
    )
    assert "unpriced_book" in out.warnings
    assert out.trades == {}


def test_a_priced_name_called_delisted_still_counts_in_the_halt_share() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _drop_last(_prices(NAMES), NAMES[:6])
    # 6 of 25 is 24%; dropping the 19 priced names from the share would change nothing to halt,
    # dropping 6 named ones that are unpriced would
    out = _build(prices=prices, holdings=holdings, delisted=frozenset(NAMES[6:]))
    assert "unpriced_book" in out.warnings


@pytest.mark.parametrize("defensive", [False, True])
def test_unnamed_dead_holdings_block_buys_but_never_exits(defensive: bool) -> None:
    holdings = {s: _held(0.02) for s in NAMES}
    prices = _drop_last(_with_safe(_prices(NAMES)), NAMES[:8], DAYS)
    signals = _signals([SAFE] if defensive else NAMES)
    exits = frozenset([NAMES[0], NAMES[24]])
    out = _build(signals, prices, holdings=holdings, hard_exits=exits)
    assert NAMES[24] not in out.weights
    assert out.reasons[NAMES[0]] == ("hard_exit_blocked_stale_prices",)
    assert all(t < 0 for t in out.trades.values())
    assert (len(out.trades) > 1) is defensive


def test_a_name_dropped_for_a_bad_price_still_counts_towards_the_halt() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _with_safe(_prices(NAMES)).with_columns(
        pl.when(pl.col("symbol").is_in(NAMES[:8]) & (pl.col("date") == LAST))
        .then(1e300)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    out = _build(prices=prices, holdings=holdings, hard_exits=frozenset([NAMES[24]]))
    assert "unpriced_book" in out.warnings
    assert out.trades == pytest.approx({NAMES[24]: -0.04})


# -- held, priced names with too little history -------------------------------


def _short(symbol: str, rows: int, daily_vol: float = 0.01) -> pl.DataFrame:
    """MANY and the safe ETF, with only the last `rows` sessions of `symbol`."""
    prices = _with_safe(_prices(MANY, daily_vol))
    return prices.filter((pl.col("symbol") != symbol) | (pl.col("date") > LAST - timedelta(rows)))


@pytest.mark.parametrize("rows", [1, 20, 60])
@pytest.mark.parametrize("weight", [0.01, 0.08])
def test_a_held_signalled_name_with_short_history_is_kept(rows: int, weight: float) -> None:
    holdings = {s: _held(0.03) for s in MANY[:25]} | {MANY[0]: _held(weight)}
    out = _many(holdings, _signals(MANY[:30]), prices=_short(MANY[0], rows), config=FREE)
    assert out.weights[MANY[0]] == weight
    assert MANY[0] not in out.trades
    assert out.reasons[MANY[0]] == ("no_volatility_estimate",)
    assert "no_volatility_estimate" in out.warnings
    assert out.trades  # the rest of the book still trades


def test_a_short_history_name_forces_no_sale_to_meet_the_volatility_target() -> None:
    prices = _with_safe(_prices(MANY, 0.05))
    holdings = _legal_book({s: 0.04 for s in MANY[:25]}, 1.0, prices)
    out = _many(holdings, _signals(MANY[:25]), prices=_short(MANY[0], 20, 0.05))
    assert out.ex_ante_vol > 0.15  # it counts, at the fallback, in the reported risk
    assert MANY[0] not in out.trades
    assert all(t > -0.01 for t in out.trades.values())
    # too few candidates: the book is kept
    kept = _many(holdings, _signals(MANY[:10]), prices=_short(MANY[0], 20, 0.05))
    assert kept.trades == {}


def test_a_short_history_name_is_kept_when_tax_held_names_are_too_risky() -> None:
    holdings = {s: _held(0.04, 340) for s in MANY[:25]} | {MANY[0]: _held(0.04)}
    signals = _signals([MANY[0], *MANY[25:]])
    out = _many(holdings, signals, prices=_short(MANY[0], 20, 0.08))
    assert out.weights[MANY[1]] < 0.04  # the volatility target trims the tax-held names
    assert MANY[0] not in out.trades


def _short_many(count: int) -> pl.DataFrame:
    """MANY and the safe ETF, with only 20 sessions of the first `count` names."""
    prices = _with_safe(_prices(MANY))
    early = pl.col("date") <= LAST - timedelta(days=20)
    return prices.filter(~(pl.col("symbol").is_in(MANY[:count]) & early))


@pytest.mark.parametrize("short", [12, 25])
@pytest.mark.parametrize("signalled", [0, 10])
def test_no_view_sells_nothing_for_want_of_an_estimate(short: int, signalled: int) -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    signals = _signals(MANY[30 : 30 + signalled])
    out = _many(holdings, signals, prices=_short_many(short))
    assert out.trades == {}
    assert "too_few_candidates" in out.warnings
    assert out.ex_ante_vol > 0.15
    assert all("no_volatility_estimate" in out.reasons[s] for s in MANY[:short])


def test_a_bad_price_day_sells_only_the_hard_exit_among_short_history_names() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    prices = _short_many(12).with_columns(
        pl.when((pl.col("symbol") == MANY[24]) & (pl.col("date") == LAST - timedelta(days=40)))
        .then(0.0)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    exits = frozenset([MANY[0]])  # a short-history name: the exit still applies
    out = _many(holdings, _signals(MANY[:30]), prices=prices, hard_exits=exits)
    assert "bad_prices" in out.warnings
    assert out.trades == pytest.approx({MANY[0]: -0.04})


def test_no_view_still_caps_a_short_history_name() -> None:
    out = _many({MANY[0]: _held(0.14)}, _signals([]), prices=_short_many(1))
    assert out.weights[MANY[0]] <= 0.10 + EPS


def test_a_flat_name_is_kept_when_tax_held_names_are_too_risky() -> None:
    holdings = {s: _held(0.04, 340) for s in MANY[:25]} | {MANY[0]: _held(0.04)}
    prices = _with_safe(_prices(MANY, 0.08)).with_columns(
        pl.when(pl.col("symbol") == MANY[0])
        .then(100.0)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )
    out = _many(holdings, _signals([MANY[0], *MANY[25:]]), prices=prices)
    assert out.weights[MANY[1]] < 0.04
    assert MANY[0] not in out.trades


# -- a missing estimate never sells another name ------------------------------


def test_tax_held_short_history_names_force_no_sale_with_a_view() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]} | {s: _held(0.04, 340) for s in MANY[:12]}
    out = _many(holdings, _signals(MANY[12:40]), prices=_short_many(12))
    assert all("tax_hold" in out.reasons[s] for s in MANY[:12])
    assert out.ex_ante_vol > 0.15
    assert out.turnover <= 0.25 + EPS
    # counted at 40% the book is over the target, so nothing is bought
    assert all(t < 0 for t in out.trades.values())
    assert all(out.weights[s] == 0.04 for s in MANY[:12])


@pytest.mark.parametrize("signals", [_signals(MANY[12:40]), _signals([SAFE])])
def test_unsignalled_short_history_names_are_sold_within_the_turnover_limit(
    signals: pl.DataFrame,
) -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    out = _many(holdings, signals, prices=_short_many(12))
    assert 0 < out.turnover <= 0.25 + EPS
    assert all(out.weights[s] < 0.04 for s in MANY[:12])


def test_a_sector_trim_treats_a_short_history_name_like_the_others() -> None:
    same = [s for s in MANY if MANY_SECTORS[s] == "IT"][:4]
    holdings = {s: _held(0.08) for s in same}
    prices = _with_safe(_prices(MANY))
    full = _many(holdings, _signals([]), prices=prices)
    early = pl.col("date") <= LAST - timedelta(days=20)
    short = _many(
        holdings, _signals([]), prices=prices.filter(~((pl.col("symbol") == same[0]) & early))
    )
    assert short.weights == pytest.approx(full.weights)


def test_a_short_history_name_does_not_stop_a_dust_trim_being_skipped() -> None:
    prices = _short_many(1)  # MANY[0]: 20 sessions
    signals = _signals(MANY[1:25])
    config = PortfolioConfig(max_turnover=10.0, target_vol=0.045)
    target = _many({}, signals, prices=prices, config=config).weights
    holdings = {s: _held(w * 0.9) for s, w in target.items()}
    holdings[MANY[1]] = _held(target[MANY[1]] + 0.0005)
    holdings[MANY[0]] = _held(0.05, 340)
    gain = {s: 1.0 for s in MANY}
    out = _many(
        holdings,
        signals,
        prices=prices,
        config=config,
        expected_gain=gain,
        round_trip_cost=0.0,
    )
    assert out.ex_ante_vol > config.target_vol
    assert out.trades == {}


@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_missing_estimates_never_push_a_legal_book_past_the_turnover_limit(
    data: st.DataObject,
) -> None:
    prices = _with_safe(_prices(MANY, data.draw(st.sampled_from([0.005, 0.02]))))
    raw = data.draw(
        st.dictionaries(st.sampled_from(MANY), st.floats(0.02, 0.10), min_size=15, max_size=30)
    )
    holdings = {
        s: _held(
            h.weight,
            days_ago=data.draw(st.sampled_from([10, 340])),
            ret=data.draw(st.sampled_from([-0.2, 0.2])),
        )
        for s, h in _legal_book(raw, 1.0, prices).items()
    }
    short = data.draw(st.permutations(sorted(raw)))[: data.draw(st.integers(8, len(raw)))]
    early = pl.col("date") <= LAST - timedelta(days=20)
    first = data.draw(st.integers(0, 20))
    signals = data.draw(
        st.sampled_from(
            [
                _signals(MANY[first : first + data.draw(st.integers(10, 25))]),
                _signals([SAFE]),
                _signals([]),
            ]
        )
    )
    out = _many(holdings, signals, prices=prices.filter(~(pl.col("symbol").is_in(short) & early)))
    assert out.turnover <= 0.25 + EPS


def test_a_short_history_name_is_still_sold_by_an_exit_rule() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    prices = _short(MANY[0], 20)
    exited = _many(holdings, _signals(MANY[:30]), prices=prices, hard_exits=frozenset([MANY[0]]))
    dropped = _many(holdings, _signals(MANY[1:30]), prices=prices, config=FREE)
    defensive = _many(
        holdings, _signals([SAFE]), prices=prices, config=PortfolioConfig(max_turnover=10.0)
    )
    for out in (exited, dropped, defensive):
        assert MANY[0] not in out.weights
    capped = _many({MANY[0]: _held(0.14)}, _signals(MANY[:30]), prices=prices, config=FREE)
    assert capped.weights[MANY[0]] <= 0.10 + EPS


def test_a_short_history_name_not_held_is_not_bought() -> None:
    out = _many({}, _signals(MANY[:30]), prices=_short(MANY[0], 20), config=FREE)
    assert MANY[0] not in out.weights


def test_one_suspended_name_does_not_stop_a_small_book() -> None:
    prices = _drop_last(_with_safe(_prices(NAMES)), [NAMES[0]], 30)
    holdings = {NAMES[0]: _held(0.05)}
    for _ in range(5):
        out = _defensive(holdings, prices=prices)
        holdings = _after(out)
    assert out.weights == pytest.approx({NAMES[0]: 0.05, SAFE: 0.95})


def test_defensive_mode_leaves_an_unpriced_stock_alone() -> None:
    holdings = {s: _held(0.04) for s in NAMES[:5]}
    out = _defensive(holdings, prices=_drop_last(_with_safe(_prices(NAMES)), [NAMES[0]]))
    assert out.weights == pytest.approx({NAMES[0]: 0.04, SAFE: 0.09})
    assert out.reasons[NAMES[0]] == ("no_fresh_price",)


def test_a_held_safe_etf_without_a_fresh_price_is_not_traded() -> None:
    prices = _with_safe(_prices(NAMES), days=DAYS - 1)
    for signals in (_signals(NAMES), _signals([SAFE])):
        out = _build(signals, prices, holdings={SAFE: _held(0.5)})
        assert out.weights[SAFE] == 0.5
        assert out.reasons[SAFE] == ("no_fresh_price",)


def test_a_new_name_without_a_price_on_the_latest_session_is_not_bought() -> None:
    prices = _drop_last(_prices(NAMES), [NAMES[0]])
    out = _build(prices=prices, config=FREE)
    assert NAMES[0] not in out.weights
    assert len(out.weights) == 24
    assert ewma_covariance(prices, NAMES, ASOF, FREE)[0] == NAMES[1:]


@settings(max_examples=40, deadline=None)
@given(data=st.data())
def test_unpriced_names_never_trade_and_never_break_the_turnover_limit(
    data: st.DataObject,
) -> None:
    prices = _with_safe(_prices(MANY, data.draw(st.sampled_from([0.005, 0.02, 0.05]))))
    raw = data.draw(
        st.dictionaries(st.sampled_from(MANY), st.floats(0.01, 0.10), min_size=1, max_size=30)
    )
    missing = data.draw(st.lists(st.sampled_from(sorted(raw)), min_size=1, max_size=4, unique=True))
    prices = _drop_last(prices, missing, data.draw(st.sampled_from([1, 5, 130])))
    holdings = {
        s: _held(h.weight, days_ago=data.draw(st.sampled_from([10, 340])))
        for s, h in _legal_book(raw, 1.0, prices).items()
    }
    first = data.draw(st.integers(0, 20))
    signals = data.draw(st.sampled_from([_signals(MANY[first : first + 20]), _signals([SAFE])]))
    out = _many(holdings, signals, prices=prices)
    assert out.turnover <= 0.25 + EPS
    for symbol in set(missing) & set(holdings):
        assert out.weights[symbol] == holdings[symbol].weight
        assert out.reasons[symbol] == ("no_fresh_price",)


# -- the clock: last session and trade date -----------------------------------


def test_prices_one_session_old_do_not_trade() -> None:
    holdings = {s: _held(0.02) for s in NAMES}
    out = _build(holdings=holdings, asof=ASOF + timedelta(days=1))
    assert out.trades == {}
    assert "stale_prices" in out.warnings


def test_a_last_session_that_contradicts_the_data_or_the_clock_raises() -> None:
    with pytest.raises(ValueError, match="last_session"):  # its close is not known yet
        _build(last_session=TRADE)
    with pytest.raises(ValueError, match="last_session"):  # the prices hold a later one
        _build(last_session=LAST - timedelta(days=1))


def test_a_trade_date_must_open_soon_after_asof() -> None:
    early = datetime.combine(TRADE, time(9, 14), tzinfo=IST)
    at_open = datetime.combine(TRADE, time(9, 15), tzinfo=IST)
    assert _build(asof=early, trade_date=TRADE).trades
    for asof, day in [
        (ASOF, LAST - timedelta(days=1)),
        (ASOF, LAST),
        (at_open, TRADE),
        (ASOF, LAST + timedelta(days=11)),
    ]:
        with pytest.raises(ValueError, match="trade_date"):
            _build(asof=asof, trade_date=day)
    assert _build(trade_date=LAST + timedelta(days=10)).trades


def test_a_negative_round_trip_cost_raises() -> None:
    bad: list[Any] = [-0.001, {NAMES[0]: -0.001}, {NAMES[0]: 0.01, NAMES[1]: -0.001}]
    for cost in bad:
        with pytest.raises(ValueError, match="round_trip_cost"):
            _build(expected_gain={NAMES[0]: 0.1}, round_trip_cost=cost)
        with pytest.raises(ValueError, match="round_trip_cost"):
            _build(round_trip_cost=cost)
    for slippage in (-0.001, float("nan")):
        with pytest.raises(ValueError, match="slippage"):
            round_trip_cost_fraction(
                "INFY", Decimal(2000), Decimal(100), LAST, slippage_per_side=slippage
            )


# -- one bad price and the names that must still be sold ----------------------


def _spoil(symbol: str, day: date, bad: float | None) -> pl.DataFrame:
    return _with_safe(_prices(NAMES)).with_columns(
        pl.when((pl.col("symbol") == symbol) & (pl.col("date") == day))
        .then(pl.lit(bad, dtype=pl.Float64))
        .otherwise(pl.col("adj_close"))
        .alias("adj_close")
    )


BAD = [0.0, -1.0, float("nan"), float("inf"), None, 1e300]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("days_back", [0, 1, 40])
def test_a_bad_price_does_not_block_other_hard_exits(bad: float | None, days_back: int) -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _spoil(NAMES[0], LAST - timedelta(days=days_back), bad)
    out = _build(prices=prices, holdings=holdings, hard_exits=frozenset([NAMES[1]]))
    assert out.weights == pytest.approx({s: 0.04 for s in NAMES if s != NAMES[1]})
    assert out.trades == pytest.approx({NAMES[1]: -0.04})  # nothing else on a day of bad data
    assert "bad_prices" in out.warnings


@pytest.mark.parametrize("bad", BAD)
def test_a_bad_price_does_not_block_defensive_mode(bad: float | None) -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    out = _defensive(holdings, prices=_spoil(NAMES[0], LAST, bad))
    assert out.weights[NAMES[0]] == 0.04
    assert out.reasons[NAMES[0]] == ("no_fresh_price",)
    assert out.turnover == pytest.approx(0.25)
    assert {"bad_prices", "defensive"} <= set(out.warnings)


def test_a_hard_exit_is_not_sold_on_its_own_bad_price() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    out = _build(
        prices=_spoil(NAMES[0], LAST, 0.0), holdings=holdings, hard_exits=frozenset([NAMES[0]])
    )
    assert out.trades == {}
    assert out.reasons[NAMES[0]] == ("hard_exit_blocked_stale_prices",)


def test_a_bad_price_still_raises_when_nothing_must_be_sold() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    for bad in BAD:
        with pytest.raises(ValueError, match="price"):
            _build(
                prices=_spoil(NAMES[0], LAST, bad),
                holdings=holdings,
                hard_exits=frozenset(["NOT_HELD"]),
            )


# -- rules a mutation once survived -------------------------------------------


@pytest.mark.parametrize(("exits", "turnover"), [(2, 0.25), (4, 0.25), (10, 0.40)])
def test_hard_exits_use_up_the_turnover_limit(exits: int, turnover: float) -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    out = _many(holdings, _signals(MANY[15:40]), hard_exits=frozenset(MANY[:exits]))
    assert out.turnover == pytest.approx(turnover)


def test_a_held_name_without_history_counts_at_forty_percent_volatility() -> None:
    prices = _prices(NAMES[:1]).tail(20)
    out = _build(_signals([]), prices, holdings={NAMES[0]: _held(0.05)})
    assert out.ex_ante_vol == pytest.approx(0.05 * 0.40)


def test_a_sector_trim_takes_the_tax_held_name_last() -> None:
    same = [s for s in NAMES if SPREAD[s] == "IT"][:4]
    holdings = {s: _held(0.08) for s in same} | {same[0]: _held(0.08, 340)}
    out = _build(_signals([s for s in NAMES if s != same[0]]), holdings=holdings)
    assert "tax_hold" in out.reasons[same[0]]
    assert out.weights[same[0]] == pytest.approx(0.08)


def test_the_band_still_buys_the_fifteen_the_sleeve_needs() -> None:
    gain = {s: 0.001 + i * 1e-5 for i, s in enumerate(NAMES)}
    out = _build(expected_gain=gain, round_trip_cost=0.006, config=FREE)
    assert set(out.weights) == set(NAMES[-15:])  # the most worthwhile fifteen


def test_round_trip_cost_is_charges_plus_dp_plus_two_slippages() -> None:
    day, price, cfg = date(2024, 6, 3), Decimal(100), costs.CostsConfig.load()
    qty = 20
    orders = sum(
        costs.charges(
            side, qty, price, "NSE_EQ_DELIVERY", day, cfg, instrument="share", symbol="INFY"
        ).total
        for side in ("buy", "sell")
    )
    dp = Decimal("23.60")  # Rs 20 plus 18% GST, once per stock sold
    raw = yaml.safe_load(VALIDATION_FILE.read_text(encoding="utf-8"))
    slippage = raw["costs"]["slippage_per_side"]
    expected = float((orders + dp) / 2000) + 2 * slippage
    assert round_trip_cost_fraction("INFY", Decimal(2000), price, day) == pytest.approx(expected)


@pytest.mark.parametrize(("days_left", "kept"), [(-1, False), (0, False), (1, True), (30, True)])
def test_tax_hold_ends_on_the_first_long_term_day(days_left: int, kept: bool) -> None:
    _check_tax_hold(days_left, kept)


def test_tax_hold_starts_thirty_days_before() -> None:
    _check_tax_hold(31, False)


def _check_tax_hold(days_left: int, kept: bool) -> None:
    entry = TRADE + timedelta(days=days_left - 1 - 365)
    assert (long_term_from(entry) - TRADE).days == days_left
    out = _build(_signals(NAMES[1:]), holdings={NAMES[0]: Holding(0.05, entry, 0.3)}, config=FREE)
    assert (NAMES[0] in out.weights) is kept


# -- selling a hedge ----------------------------------------------------------


def test_a_hedge_that_cannot_be_sold_is_reported() -> None:
    """A (tax-held) and H move against each other. Selling H would put A alone over the
    volatility target, so H is sold only in part, and then not at all: that must be visible."""
    rng = np.random.default_rng(3)
    moves = rng.normal(0, 0.12, DAYS)
    dates = [START + timedelta(days=i) for i in range(DAYS)]
    frames = [
        pl.DataFrame(
            {"symbol": [name] * DAYS, "date": dates, "adj_close": 100 * np.cumprod(1 + sign * m)}
        )
        for name, sign, m in (("A", 1, moves), ("H", -1, moves))
    ]
    config = PortfolioConfig(min_holdings=1)
    holdings = {"A": _held(0.1, 340), "H": _held(0.1, 100)}
    sectors = {"A": "IT", "H": "BANK"}

    out = _build(_signals(["A"]), pl.concat(frames), sectors, holdings, config=config)
    assert 0 < out.weights["H"] < 0.1
    assert out.weights["A"] == pytest.approx(0.1, abs=1e-6)
    assert out.ex_ante_vol == pytest.approx(0.15, abs=1e-6)
    assert "sells_held_by_volatility" in out.warnings
    assert "sell_held_by_volatility" in out.reasons["H"]

    held = {"A": _held(out.weights["A"], 340), "H": _held(out.weights["H"], 100)}
    stalled = _build(_signals(["A"]), pl.concat(frames), sectors, held, config=config)
    assert sum(abs(t) for t in stalled.trades.values()) < 1e-6
    assert "sells_held_by_volatility" in stalled.warnings


def test_a_short_history_name_does_not_get_a_hedge_sold() -> None:
    rng = np.random.default_rng(3)
    moves = rng.normal(0, 0.12, DAYS)
    dates = [START + timedelta(days=i) for i in range(DAYS)]
    pair = [
        pl.DataFrame(
            {"symbol": [name] * DAYS, "date": dates, "adj_close": 100 * np.cumprod(1 + sign * m)}
        )
        for name, sign, m in (("A", 1, moves), ("H", -1, moves))
    ]
    prices = pl.concat([*pair, _prices(["Z"]).tail(20)])
    config = PortfolioConfig(min_holdings=1)
    holdings = {"A": _held(0.1, 340), "H": _held(0.1, 100)}
    sectors = {"A": "IT", "H": "BANK", "Z": "AUTO"}
    without = _build(_signals(["A"]), prices, sectors, holdings, config=config)
    holdings["Z"] = _held(0.1, 340)
    out = _build(_signals(["A"]), prices, sectors, holdings, config=config)
    assert out.weights["H"] == pytest.approx(without.weights["H"])
    assert out.weights["A"] == pytest.approx(without.weights["A"])
    assert out.weights["Z"] == 0.1


@pytest.mark.parametrize("signalled", [True, False])
def test_a_flat_stock_counts_like_a_missing_estimate(signalled: bool) -> None:
    full = _with_safe(_prices(MANY, 0.02))
    six = pl.col("symbol").is_in(MANY[:6])
    flat = full.with_columns(
        pl.when(six).then(100.0).otherwise(pl.col("adj_close")).alias("adj_close")
    )
    short = full.filter(~(six & (pl.col("date") <= LAST - timedelta(days=20))))
    holdings = {s: _held(0.02) for s in MANY[6:25]} | {s: _held(0.04, 340) for s in MANY[:6]}
    signals = _signals(MANY[0 if signalled else 6 : 40])
    out = _many(holdings, signals, prices=flat, config=FREE)
    same = _many(holdings, signals, prices=short, config=FREE)
    assert any(t > 0 for t in out.trades.values())
    assert out.ex_ante_vol <= 0.15 + EPS
    assert out.trades == pytest.approx(same.trades)
    assert out.ex_ante_vol == pytest.approx(same.ex_ante_vol)


@pytest.mark.parametrize("weight", [0.0, 0.01, 0.08])
def test_a_priced_delisted_name_is_not_bought_nor_sold_for_it(weight: float) -> None:
    holdings = {s: _held(0.03) for s in MANY[1:25]}
    if weight:
        holdings[MANY[0]] = _held(weight)
    out = _many(holdings, _signals(MANY[:30]), config=FREE, delisted=frozenset([MANY[0]]))
    assert out.weights.get(MANY[0], 0.0) == weight
    assert out.trades  # the rest still trades
    if weight:
        assert out.reasons[MANY[0]] == ("delisted",)


def test_delisted_does_not_change_how_a_name_is_sold() -> None:
    holdings = {s: _held(0.04) for s in MANY[:25]}
    gone = frozenset([MANY[0]])
    signals = _signals(MANY[1:30])
    out = _many(holdings, signals, config=FREE, delisted=gone)
    assert out == _many(holdings, signals, config=FREE)
    assert MANY[0] not in out.weights
    exited = _many(holdings, _signals(MANY[:30]), config=FREE, delisted=gone, hard_exits=gone)
    assert MANY[0] not in exited.weights


# -- limits around an unpriced name -------------------------------------------


def test_a_sector_trim_leaves_the_unpriced_name_alone() -> None:
    same = [s for s in NAMES if SPREAD[s] == "IT"][:4]
    others = [s for s in NAMES if SPREAD[s] != "IT"][:10]
    holdings = {s: _held(0.08) for s in same} | {s: _held(0.05) for s in others}
    out = _build(_signals([]), _drop_last(_prices(NAMES), [same[0]]), holdings=holdings)
    assert out.weights[same[0]] == 0.08
    assert sum(out.weights[s] for s in same) == pytest.approx(0.299)


def test_a_volatility_trim_leaves_the_unpriced_name_alone() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    prices = _drop_last(_prices(NAMES, 0.08), [NAMES[0]])
    out = _build(_signals([]), prices, holdings=holdings)
    assert out.weights[NAMES[0]] == 0.04
    assert out.weights[NAMES[1]] < 0.04
    assert out.ex_ante_vol == pytest.approx(0.15 - 0.0025, abs=1e-6)


def test_a_one_day_gap_keeps_the_names_own_volatility_estimate() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    full = _build(_signals([]), holdings=holdings).ex_ante_vol
    out = _build(_signals([]), _drop_last(_prices(NAMES), [NAMES[0]]), holdings=holdings)
    assert out.ex_ante_vol == pytest.approx(full, rel=0.05)  # the 40% fallback adds far more


def test_a_last_session_more_than_ten_days_old_makes_no_trades() -> None:
    out = _build(asof=ASOF + timedelta(days=11), last_session=LAST)
    assert out.trades == {}
    assert "stale_prices" in out.warnings


# -- the volatility floor -----------------------------------------------------


def _one_nearly_flat() -> pl.DataFrame:
    """NAMES, the first of them moving 0.1% as much as the rest."""
    return pl.concat([_prices(NAMES[:1], 0.00001), _prices(NAMES[1:], seed=2)])


def test_a_nearly_flat_candidate_is_sized_at_the_volatility_floor() -> None:
    prices = _one_nearly_flat()
    out = _build(prices=prices, config=FREE)
    other = math.sqrt(ewma_covariance(prices, NAMES[1:2], ASOF, FREE)[1][0, 0])
    assert out.weights[NAMES[0]] / out.weights[NAMES[1]] == pytest.approx(other / VOL_FLOOR)
    assert sum(out.weights.values()) == pytest.approx(1.0)


def test_a_nearly_flat_candidate_does_not_get_the_book_sold() -> None:
    holdings = {s: _held(0.04) for s in NAMES}
    out = _build(prices=_one_nearly_flat(), holdings=holdings, config=FREE)
    assert sum(out.weights.values()) == pytest.approx(1.0)
    assert all(out.weights[s] > 0.03 for s in NAMES)


# -- a delisted safe ETF ------------------------------------------------------


@pytest.mark.parametrize("weight", [0.0, 0.5])
def test_a_delisted_safe_etf_is_not_bought_in_defensive_mode(weight: float) -> None:
    holdings = {NAMES[0]: _held(0.05)}
    if weight:
        holdings[SAFE] = _held(weight)
    out = _defensive(holdings, delisted=frozenset([SAFE]))
    assert out.weights.get(SAFE, 0.0) == weight
    assert out.trades == pytest.approx({NAMES[0]: -0.05})
    assert "delisted" in out.reasons[SAFE]


def test_delisted_does_not_force_the_safe_etf_to_be_sold() -> None:
    gone = frozenset([SAFE])
    assert _defensive({SAFE: _held(1.0)}, delisted=gone).trades == {}
    # over the budget it is still trimmed, as it would be anyway
    over = _defensive({SAFE: _held(0.8)}, delisted=gone, budget=0.6)
    assert over.weights == pytest.approx({SAFE: 0.6})


def test_a_delisted_safe_etf_over_the_budget_is_trimmed_by_the_defensive_step() -> None:
    """The later limit pass would reach the same weight either way, but report it as `limit_cut`,
    and say nothing when the sale does not fit in the turnover limit."""
    gone = frozenset([SAFE])
    out = _defensive({SAFE: _held(0.8)}, delisted=gone, budget=0.6)
    assert out.weights == pytest.approx({SAFE: 0.6})
    assert out.reasons[SAFE] == ("delisted", "defensive")
    assert "turnover_limited" in _defensive({SAFE: _held(1.0)}, delisted=gone, budget=0.6).warnings
