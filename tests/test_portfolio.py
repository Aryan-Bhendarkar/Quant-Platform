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
    a = _build(prices=full, asof=early, trade_date=LAST, config=FREE)
    b = _build(prices=moved, asof=early, trade_date=LAST, config=FREE)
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
    assert "stale_prices" not in _build(asof=ASOF + timedelta(days=10)).warnings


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
