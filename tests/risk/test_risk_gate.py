"""qp.risk.gate.check: every rule of config/risk_limits.yaml, buys and exits."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from qp.data.risk_flags import FLAG_NAMES
from qp.decision import stops
from qp.decision.portfolio import PortfolioConfig
from qp.risk import gate
from qp.risk.config import parse
from qp.risk.gate import (
    BLOCKING_FLAGS,
    Covariance,
    FlagCheck,
    GateState,
    Instrument,
    Order,
    Position,
    Quote,
    check,
)
from qp.risk.killswitch import KillStatus
from qp.validation.costs import CostsConfig, charges

ROOT = Path(__file__).resolve().parents[2]
CONFIG = parse((ROOT / "config" / "risk_limits.yaml").read_text(encoding="utf-8"))
COSTS = CostsConfig.load()

LAST = date(2026, 12, 24)
TRADE = date(2026, 12, 28)
NOW = datetime(2026, 12, 24, 14, 0, tzinfo=UTC)  # 19:30 IST
D = Decimal

STOCKS = [f"S{i:02d}" for i in range(20)]
SAFE, INDEX = "LIQUIDBEES", "NIFTYBEES"
ALL = [*STOCKS, "NEW", "NEW2", SAFE, INDEX]
RUNNING = KillStatus(halted=False, reason="")


def covariance(vol: float = 0.20, correlation: float = 0.3) -> Covariance:
    names = tuple(ALL)
    matrix = tuple(
        tuple(
            0.0 if SAFE in (a, b) else vol * vol * (1.0 if a == b else correlation) for b in names
        )
        for a in names
    )
    return Covariance(LAST, names, matrix)


def instruments() -> dict[str, Instrument]:
    out = {s: Instrument("share", f"sector{i % 5}") for i, s in enumerate([*STOCKS, "NEW", "NEW2"])}
    out[SAFE] = Instrument("etf", None)
    out[INDEX] = Instrument("etf", None, D("0.40"))
    return out


def flags(flagged: frozenset[str] = frozenset()) -> FlagCheck:
    return FlagCheck(TRADE, BLOCKING_FLAGS, frozenset(ALL), flagged)


def state(**changes: Any) -> GateState:
    """A healthy paper book: Rs 10 lakh cash, no holdings."""
    base = GateState(
        config=CONFIG,
        now=NOW,
        trade_date=TRADE,
        last_session=LAST,
        holdings_session=LAST,
        pending_sessions=0,
        unchecked_sessions=0,
        mode="paper",
        graduated=False,
        kill=RUNNING,
        reconciled=True,
        order_errors=0,
        cash=D("1000000"),
        equity_peak=D("1000000"),
        holdings={},
        open_orders=(),
        turnover_used=D(0),
        quotes={s: Quote(D(100), LAST) for s in ALL},
        instruments=instruments(),
        flags=flags(),
        atr={s: 2.0 for s in ALL},
        covariance=covariance(),
        costs=COSTS,
        build=None,
        running_share=D(1),
        rung_active=False,
        stuck={},
        stressed=False,
    )
    return replace(base, **changes)


def held(symbols: list[str], quantity: int = 500, **changes: Any) -> GateState:
    """A book of `symbols` at Rs 100 (average cost 90), total equity Rs 10 lakh."""
    holdings = {s: Position(quantity, D(90)) for s in symbols}
    cash = D("1000000") - 100 * quantity * len(symbols)
    return state(**{"holdings": holdings, "cash": cash, **changes})


BOOK = STOCKS[:16]  # 16 names of 5% each


def buy(symbol: str, quantity: int = 100, **changes: Any) -> Order:
    return replace(Order(symbol, "buy", quantity, D(100)), **changes)


def sell(symbol: str, quantity: int = 100, **changes: Any) -> Order:
    return replace(Order(symbol, "sell", quantity, D(100)), **changes)


def starter(quantity: int = 100) -> list[Order]:
    return [buy(s, quantity) for s in STOCKS[:15]]


def one(result: gate.GateResult) -> gate.Verdict:
    (verdict,) = [*result.approved, *result.trimmed, *result.rejected]
    return verdict


def reasons(result: gate.GateResult, symbol: str, side: str = "buy") -> tuple[str, ...]:
    for verdict in [*result.approved, *result.trimmed, *result.rejected]:
        if (verdict.order.symbol, verdict.order.side) == (symbol, side):
            return verdict.reasons
    raise KeyError(symbol)


def approved_qty(result: gate.GateResult, symbol: str) -> int:
    return sum(v.quantity for v in [*result.approved, *result.trimmed] if v.order.symbol == symbol)


def assert_buy_rejected(order: Order, the_state: GateState, reason: str) -> None:
    verdict = one(check([order], the_state))
    assert verdict.quantity == 0, verdict
    assert reason in verdict.reasons, verdict.reasons


def assert_exit_passes(the_state: GateState, symbol: str = "S00", quantity: int = 500) -> None:
    approved, trimmed, rejected = check([sell(symbol, quantity)], the_state)
    assert not trimmed and not rejected, rejected
    assert approved[0].quantity == quantity


# --- the healthy case ---------------------------------------------------------------------------


def test_a_clean_initial_rebalance_is_approved() -> None:
    approved, trimmed, rejected = check(starter(), state())
    assert len(approved) == 15 and not trimmed and not rejected


def test_check_is_pure_and_does_not_depend_on_order() -> None:
    orders = [*starter(900), buy("NEW", 900)]
    assert check(orders, state()) == check(orders, state())
    by_symbol = lambda result: {v.order.symbol: v.quantity for part in result for v in part}  # noqa: E731
    assert by_symbol(check(orders, state())) == by_symbol(check(orders[::-1], state()))


def test_a_verdict_gives_the_order_to_send() -> None:
    verdict = one(check([buy("S00", 2000)], held(BOOK)))
    assert verdict.sendable is not None and verdict.sendable.quantity == verdict.quantity == 500
    refused = one(check([sell("S19")], held(BOOK)))
    assert refused.sendable is None


# --- global: config, time, state ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"config": None}, "no_risk_config"),
        ({"now": datetime(2026, 12, 24, 10, 59, tzinfo=UTC)}, "last_close_not_known"),
        ({"now": datetime(2026, 12, 28, 3, 45, tzinfo=UTC)}, "trade_session_not_ahead"),
        ({"now": datetime(2026, 12, 24, 14, 0)}, "bad_clock"),  # noqa: DTZ001
        ({"trade_date": date(2027, 1, 10)}, "stale_data"),
        ({"holdings": None}, "holdings_unknown"),
        ({"holdings_session": date(2026, 12, 23)}, "stale_state"),
        ({"holdings_session": None}, "stale_state"),
        ({"pending_sessions": 6}, "too_many_pending_sessions"),
        ({"pending_sessions": None}, "too_many_pending_sessions"),
        ({"pending_sessions": -1}, "too_many_pending_sessions"),
        ({"open_orders": None}, "open_orders_unknown"),
        ({"open_orders": (Order("S00", "sell", 0, D(100)),)}, "open_orders_unknown"),
        ({"reconciled": False}, "unreconciled"),
        ({"reconciled": None}, "unreconciled"),
    ],
)
def test_a_state_that_cannot_be_trusted_rejects_everything(
    changes: dict[str, Any], reason: str
) -> None:
    result = check([buy("NEW"), sell("S00")], held(BOOK, **changes))
    assert not result.approved and not result.trimmed
    assert all(reason in v.reasons for v in result.rejected), result.rejected


@pytest.mark.parametrize("pending", [1, 5])
def test_pending_sessions_block_buys_not_exits(pending: int) -> None:
    the_state = held(BOOK, pending_sessions=pending)
    assert_buy_rejected(buy("NEW"), the_state, "pending_sessions")
    assert_buy_rejected(buy(SAFE), the_state, "pending_sessions")
    assert_exit_passes(the_state)


def test_the_move_to_the_safe_etf_also_waits_for_pending_sessions() -> None:
    the_state = held(BOOK, pending_sessions=1, kill=KillStatus(halted=True, reason="manual"))
    assert_buy_rejected(buy(SAFE, origin="kill_switch"), the_state, "pending_sessions")


# --- order shape and price ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"order_type": "MARKET"}, "not_a_limit_order"),
        ({"segment": "NSE_FO"}, "segment_not_allowed"),
        ({"product": "MIS"}, "not_delivery"),
        ({"product": "MTF"}, "not_delivery"),
        ({"variety": "REGULAR"}, "not_next_open"),
        ({"quantity": 0}, "bad_quantity"),
        ({"quantity": -5}, "bad_quantity"),
        ({"quantity": True}, "bad_quantity"),
        ({"quantity": 1.5}, "bad_quantity"),
        ({"limit_price": D("NaN")}, "bad_limit_price"),
        ({"limit_price": D(0)}, "bad_limit_price"),
        ({"limit_price": 100.0}, "bad_limit_price"),
    ],
)
def test_order_shape(changes: dict[str, Any], reason: str) -> None:
    for order in (buy("NEW", **changes), sell("S00", **changes)):
        verdict = one(check([order], held(BOOK)))
        assert verdict.quantity == 0 and reason in verdict.reasons, verdict


def test_an_unknown_side_is_rejected() -> None:
    assert one(check([replace(buy("NEW"), side="short")], held(BOOK))).reasons == ("bad_side",)


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize(
    ("price", "allowed"), [("102", True), ("98", True), ("102.01", False), ("97.99", False)]
)
def test_limit_price_within_two_percent_of_last_close(side: str, price: str, allowed: bool) -> None:
    symbol = "NEW" if side == "buy" else "S00"
    order = Order(symbol, side, 10, D(price))
    verdict = one(check([order], held(BOOK)))
    assert (verdict.quantity == 10) is allowed
    assert allowed or "price_outside_band" in verdict.reasons


@pytest.mark.parametrize(
    "quote",
    [
        None,
        Quote(D(100), date(2026, 12, 23)),
        Quote(D("NaN"), LAST),
        Quote(D(0), LAST),
        Quote(100.0, LAST),
    ],  # type: ignore[arg-type]
)
def test_no_fresh_price_rejects_that_name(quote: Quote | None) -> None:
    quotes = {s: Quote(D(100), LAST) for s in ALL}
    for symbol in ("NEW", "S00"):
        if quote is None:
            del quotes[symbol]
        else:
            quotes[symbol] = quote
    result = check([buy("NEW"), sell("S00"), sell("S01")], held(BOOK, quotes=quotes))
    assert "no_fresh_price" in reasons(result, "NEW")
    assert "no_fresh_price" in reasons(result, "S00", "sell")
    assert approved_qty(result, "S01") == 100  # the priced exit still goes


def test_no_quotes_at_all() -> None:
    assert_buy_rejected(buy("NEW"), held(BOOK, quotes=None), "no_fresh_price")


def test_an_unpriced_holding_blocks_buys_not_exits() -> None:
    quotes = {s: Quote(D(100), LAST) for s in ALL if s != "S05"}
    the_state = held(BOOK, quotes=quotes)
    assert_buy_rejected(buy("NEW"), the_state, "unpriced_holding")
    assert_exit_passes(the_state)


# --- shorts -------------------------------------------------------------------------------------


def test_no_short_selling() -> None:
    assert one(check([sell("NEW")], held(BOOK))).reasons == ("no_short",)
    verdict = one(check([sell("S00", 800)], held(BOOK)))
    assert verdict.quantity == 500 and verdict.reasons == ("no_short",)


def test_open_and_earlier_sells_reduce_what_can_be_sold() -> None:
    the_state = held(BOOK, open_orders=(sell("S00", 200),))
    result = check([sell("S00", 200), sell("S00", 200)], the_state)
    assert [v.quantity for v in result.approved] == [200]
    assert [v.quantity for v in result.trimmed] == [100]
    assert check([sell("S00", 200)], held(BOOK, open_orders=(sell("S00", 500),))).rejected


@pytest.mark.parametrize("position", [Position(-5, D(90)), Position(1.5, D(90))])  # type: ignore[arg-type]
def test_a_bad_holding_is_not_sold_and_blocks_buys(position: Position) -> None:
    the_state = held(BOOK, holdings={"S00": position})
    assert check([sell("S00", 1)], the_state).rejected
    assert_buy_rejected(buy("NEW"), the_state, "unpriced_holding")


def test_a_closed_position_is_not_a_holding() -> None:
    the_state = held(BOOK, holdings={**held(BOOK).holdings, "NEW": Position(0, None)})  # type: ignore[dict-item]
    assert one(check([buy("NEW")], the_state)).quantity == 100
    assert one(check([sell("NEW")], the_state)).reasons == ("no_short",)


# --- instruments --------------------------------------------------------------------------------


def test_only_allowed_etfs_and_known_instruments_are_bought() -> None:
    known = instruments()
    known["GOLDBEES"] = Instrument("etf", "gold")
    known["ODD"] = Instrument("future", "x")
    known["NEW2"] = Instrument("etf", "x")
    del known["NEW"]
    quotes = {s: Quote(D(100), LAST) for s in [*ALL, "GOLDBEES", "ODD"]}
    the_state = held(BOOK, instruments=known, quotes=quotes)
    assert_buy_rejected(buy("GOLDBEES"), the_state, "etf_not_allowed")
    assert_buy_rejected(buy("NEW2"), the_state, "etf_not_allowed")
    assert_buy_rejected(buy("ODD"), the_state, "unknown_instrument")
    assert_buy_rejected(buy("NEW"), the_state, "unknown_instrument")
    assert_buy_rejected(buy("NEW"), held(BOOK, instruments=None), "unknown_instrument")


def test_an_allowed_etf_labelled_a_share_is_rejected() -> None:
    known = instruments() | {INDEX: Instrument("share", "x")}
    assert_buy_rejected(buy(INDEX), held(BOOK, instruments=known), "unknown_instrument")


def test_holding_an_instrument_we_may_not_buy_does_not_stop_its_exit() -> None:
    assert_exit_passes(held(BOOK, instruments={}))
    assert_exit_passes(held(BOOK, instruments=None))


# --- duplicates ---------------------------------------------------------------------------------


def test_a_repeated_buy_or_an_open_buy_is_rejected() -> None:
    result = check([buy("NEW"), buy("NEW")], held(BOOK))
    assert [v.reasons for v in result.rejected] == [("duplicate_buy",)] * 2
    assert_buy_rejected(buy("NEW"), held(BOOK, open_orders=(buy("NEW"),)), "open_order_exists")


def test_a_buy_and_a_sell_of_one_name_keeps_the_exit() -> None:
    result = check([buy("S00", 10), sell("S00", 500)], held(BOOK))
    assert "buy_and_sell_same_symbol" in reasons(result, "S00")
    assert approved_qty(result, "S00") == 500


# --- per stock ----------------------------------------------------------------------------------


def test_ten_percent_per_stock() -> None:
    verdict = one(check([buy("S00", 2000)], held(BOOK)))  # 5% held, 5% of room
    assert verdict.quantity == 500 and verdict.reasons == ("max_weight_per_stock",)
    full = held(BOOK, quantity=500, holdings={"S00": Position(1000, D(90))}, cash=D(900000))
    assert check([buy("S00", 1)], full).rejected


def test_the_stock_cap_counts_the_limit_price() -> None:
    order = buy("NEW", 2000, limit_price=D(102))
    assert one(check([order], held(BOOK))).quantity == int(D(100000) // D(102))


def test_the_stock_cap_does_not_stop_an_exit() -> None:
    over = held(BOOK, holdings={"S00": Position(9000, D(90))}, cash=D(100000))
    assert_exit_passes(over, quantity=9000)


def test_the_safe_etf_is_exempt_from_the_stock_cap() -> None:
    the_state = state(turnover_used=D(0))
    assert one(check([buy(SAFE, 2000)], the_state)).quantity == 2000


def test_the_index_etf_is_not_held_to_the_stock_cap() -> None:
    # fix 1: 20% of equity goes through; only the cash (less charges) limits it here
    verdict = one(check([buy(INDEX, 2000)], held(BOOK)))
    assert verdict.quantity == 1999 and verdict.reasons == ("no_leverage",)


# --- sector -------------------------------------------------------------------------------------


def test_thirty_percent_per_sector() -> None:
    # sector0 holds S00, S05, S10, S15 = 20% of equity: 10% of room, shared
    result = check(
        [buy("NEW", 800), buy("S00", 400)],
        held(BOOK, instruments=instruments() | {"NEW": Instrument("share", "sector0")}),
    )
    assert approved_qty(result, "NEW") + approved_qty(result, "S00") <= 1000
    assert "max_sector_weight" in reasons(result, "NEW")


def unlabelled(*symbols: str) -> dict[str, Instrument]:
    return instruments() | {s: Instrument("share", None) for s in symbols}


@pytest.mark.parametrize("sector", [None, ""])
def test_an_unlabelled_share_is_bought_within_every_sectors_room(sector: str | None) -> None:
    # fix 4 (rules rewrite): no label is not a bar; the name counts against every sector.
    # sector0 holds 20% of equity, the fullest, so 10% is the room
    known = instruments() | {"NEW": Instrument("share", sector)}
    result = check([buy("NEW", 800)], held(BOOK, instruments=known))
    assert approved_qty(result, "NEW") == 800
    assert_exit_passes(held(BOOK, instruments=known))


def test_an_unlabelled_buy_is_cut_to_the_room_of_a_held_only_sector() -> None:
    # sector "one" holds 25% and nothing of it is bought
    one_sector = {s: Instrument("share", "one") for s in STOCKS[:5]}
    known = unlabelled("NEW") | one_sector
    result = check([buy("NEW", 900)], held(BOOK, instruments=known))
    assert approved_qty(result, "NEW") == 500
    assert "max_sector_weight" in reasons(result, "NEW")


def test_unlabelled_buys_share_one_cap_when_nothing_is_labelled() -> None:
    known = {s: Instrument("share", None) for s in ALL}
    result = check(starter(300), state(instruments=known))
    assert not result.approved  # 45% asked; 30% fits, under 15 names is another rule's business
    spent = sum(v.quantity for v in [*result.approved, *result.trimmed]) * 100
    assert spent <= 300_000


def test_an_unlabelled_buy_and_a_labelled_buy_share_the_sector_room() -> None:
    # sector0 holds 20%: NEW (sector0) and NEW2 (no label) have 10% between them
    known = unlabelled("NEW2") | {"NEW": Instrument("share", "sector0")}
    result = check([buy("NEW", 800), buy("NEW2", 800)], held(BOOK, instruments=known))
    assert 0 < approved_qty(result, "NEW") + approved_qty(result, "NEW2") <= 1000


def test_the_index_etf_needs_no_sector_and_is_capped_at_its_sleeves_share() -> None:
    # fix 1: not the 10% stock cap; 40% of Rs 10 lakh is 4000 units at Rs 100
    result = check([buy(INDEX, 5000)], state(turnover_used=D(0), equity_peak=D("1000000")))
    assert approved_qty(result, INDEX) == 2500  # the 25% turnover limit binds first
    held_index = held([INDEX], quantity=3000)
    result = check([buy(INDEX, 2000)], held_index)
    assert approved_qty(result, INDEX) == 1000
    assert "max_sleeve_weight" in reasons(result, INDEX)


def test_an_etf_with_no_sleeve_share_is_refused() -> None:
    known = instruments() | {INDEX: Instrument("etf", None)}
    assert_buy_rejected(buy(INDEX), state(instruments=known), "no_sleeve_cap")


def test_the_safe_etf_stays_uncapped() -> None:
    result = check([buy(SAFE, 2400)], held([SAFE], quantity=6000))
    assert approved_qty(result, SAFE) == 2400


def test_etfs_are_left_out_of_the_sector_sums() -> None:
    # 30% in the index ETF leaves every sector's room untouched, for a name with no label too
    holdings = {s: Position(100, D(90)) for s in STOCKS[:15]} | {INDEX: Position(3000, D(90))}
    the_state = state(holdings=holdings, cash=D(550000), instruments=unlabelled("NEW"))
    assert approved_qty(check([buy("NEW", 900)], the_state), "NEW") == 900


def test_an_unlabelled_holding_can_be_sold() -> None:
    assert_exit_passes(held(BOOK, instruments=unlabelled("S00")))


def test_held_names_with_no_sector_count_in_every_sector() -> None:
    known = instruments() | {s: Instrument("share", None) for s in STOCKS[:6]}  # 30% unknown
    assert_buy_rejected(buy("NEW"), held(BOOK, instruments=known), "max_sector_weight")


def test_a_full_sector_does_not_stop_an_exit() -> None:
    known = {s: Instrument("share", "one") for s in ALL}
    assert_exit_passes(held(BOOK, instruments=known))


# --- minimum holdings ---------------------------------------------------------------------------


def test_fifteen_holdings_in_the_momentum_sleeve() -> None:
    result = check(starter()[:14], state())
    assert len(result.rejected) == 14
    assert result.rejected[0].reasons == ("min_holdings",)


def test_a_rejected_name_does_not_count_towards_the_minimum() -> None:
    result = check([*starter()[:14], buy("NEW")], state(flags=flags(frozenset({"NEW"}))))
    assert len(result.rejected) == 15


def test_exits_below_the_minimum_go_through() -> None:
    assert_exit_passes(held(STOCKS[:3]))


def test_a_full_exit_in_the_batch_lowers_the_count() -> None:
    result = check([sell("S00", 500), sell("S01", 500), buy("NEW")], held(STOCKS[:15]))
    assert "min_holdings" in reasons(result, "NEW")
    assert len(result.approved) == 2


def test_etf_buys_are_not_held_to_the_minimum() -> None:
    assert one(check([buy(INDEX)], state())).quantity == 100


# --- volatility ---------------------------------------------------------------------------------


def test_target_volatility_trims_buys() -> None:
    wild = covariance(vol=1.0, correlation=0.9)  # 25% of turnover would be 24% volatility
    result = check(starter(600), state(covariance=wild))
    assert result.trimmed and "target_annual_volatility" in result.trimmed[0].reasons
    weights = [0.0001 * v.quantity for v in result.trimmed]  # 100 rupees of 10 lakh
    total = sum(weights)
    vol = (1.0 * (sum(w * w for w in weights) * 0.1 + 0.9 * total * total)) ** 0.5
    assert vol <= 0.15


def test_a_book_already_over_the_volatility_target_buys_nothing_and_can_exit() -> None:
    wild = covariance(vol=0.60, correlation=0.9)
    the_state = held(BOOK, covariance=wild)
    assert_buy_rejected(buy("NEW"), the_state, "target_annual_volatility")
    assert_exit_passes(the_state)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        replace(covariance(), session=date(2026, 12, 23)),
        replace(covariance(), matrix=covariance().matrix[:-1]),
        replace(covariance(), matrix=((float("nan"),) * len(ALL),) * len(ALL)),
        covariance(correlation=-0.9),  # not positive semi-definite: variances would cancel out
        replace(covariance(), matrix=(covariance(vol=0.3).matrix[0], *covariance().matrix[1:])),
    ],
)
def test_no_usable_covariance_blocks_buys_not_exits(bad: Covariance | None) -> None:
    the_state = held(BOOK, covariance=bad)
    assert_buy_rejected(buy("NEW"), the_state, "no_covariance")
    assert_exit_passes(the_state)
    assert one(check([buy(SAFE)], the_state)).quantity == 100


def without(symbol: str) -> Covariance:
    full = covariance()
    keep = [i for i, s in enumerate(full.symbols) if s != symbol]
    return Covariance(
        LAST,
        tuple(full.symbols[i] for i in keep),
        tuple(tuple(full.matrix[i][j] for j in keep) for i in keep),
    )


def test_no_volatility_estimate_blocks_the_buy() -> None:
    assert_buy_rejected(buy("NEW"), held(BOOK, covariance=without("NEW")), "no_volatility_estimate")
    assert_buy_rejected(
        buy("NEW"), held(BOOK, covariance=covariance(vol=0.0)), "no_volatility_estimate"
    )
    assert_buy_rejected(buy("NEW"), held(BOOK, covariance=without("S03")), "unestimated_holding")
    assert_exit_passes(held(BOOK, covariance=without("S00")))


# --- turnover -----------------------------------------------------------------------------------


def test_twenty_five_percent_daily_turnover() -> None:
    result = check(starter(300), state())  # 45% asked
    spent = sum(100 * v.quantity for v in result.trimmed)
    assert len(result.trimmed) == 15 and 240000 < spent <= 250000
    assert "max_daily_turnover" in result.trimmed[0].reasons


def test_sells_and_earlier_trades_use_up_the_turnover() -> None:
    assert_buy_rejected(buy("NEW"), held(BOOK, turnover_used=D(250000)), "max_daily_turnover")
    open_sells = held(BOOK, open_orders=tuple(sell(s, 500) for s in BOOK[:5]))
    assert_buy_rejected(buy("NEW"), open_sells, "max_daily_turnover")
    result = check([*(sell(s, 500) for s in STOCKS[:5]), buy("NEW")], held(STOCKS[:20]))
    assert "max_daily_turnover" in reasons(result, "NEW")


def test_exits_are_never_held_back_by_turnover() -> None:
    result = check([sell(s, 500) for s in BOOK], held(BOOK, turnover_used=D(10**9)))
    assert len(result.approved) == 16
    assert_exit_passes(held(BOOK, turnover_used=None))


def test_unknown_turnover_blocks_buys() -> None:
    for used in (None, D(-1)):
        assert_buy_rejected(buy("NEW"), held(BOOK, turnover_used=used), "turnover_unknown")


# --- leverage -----------------------------------------------------------------------------------


def total_cost(symbol: str, quantity: int, price: Decimal = Decimal(100)) -> Decimal:
    fees = charges(
        "buy", quantity, price, "NSE_EQ_DELIVERY", TRADE, COSTS, instrument="share", symbol=symbol
    )
    return price * quantity + fees.total


def test_buys_never_exceed_cash_with_charges() -> None:
    the_state = held(
        BOOK, holdings={s: Position(600, D(90)) for s in BOOK}, cash=D(10000), equity_peak=D(970000)
    )
    verdict = one(check([buy("NEW", 100)], the_state))
    assert 0 < verdict.quantity < 100 and "no_leverage" in verdict.reasons
    assert total_cost("NEW", verdict.quantity) <= 10000 < total_cost("NEW", verdict.quantity + 1)


def test_sale_proceeds_and_open_buys_are_not_spendable() -> None:
    the_state = held(BOOK, cash=D(0), equity_peak=D(800000))
    result = check([sell("S00", 500), buy("NEW")], the_state)
    assert "no_leverage" in reasons(result, "NEW") and approved_qty(result, "S00") == 500
    spent = held(BOOK, cash=D(10010), open_orders=(buy("NEW2"),), equity_peak=D(800000))
    assert_buy_rejected(buy("NEW"), spent, "no_leverage")


def test_a_cash_amount_that_only_the_minimum_fees_exceed() -> None:
    verdict = one(check([buy("NEW", 2)], held(BOOK, cash=D(201), equity_peak=D(800000))))
    assert verdict.quantity == 1


@pytest.mark.parametrize("cash", [None, D(-1), D("NaN")])
def test_unknown_cash_blocks_buys_not_exits(cash: Decimal | None) -> None:
    the_state = held(BOOK, cash=cash)
    assert_buy_rejected(buy("NEW"), the_state, "unpriced_holding")
    assert_exit_passes(the_state)


@pytest.mark.parametrize("costs", [None, replace(COSTS, segments={})])
def test_charges_that_cannot_be_priced_block_the_buy(costs: CostsConfig | None) -> None:
    the_state = held(BOOK, costs=costs)
    assert_buy_rejected(buy("NEW"), the_state, "charges_unknown")
    assert_exit_passes(the_state)


def test_an_open_buy_that_cannot_be_priced_blocks_buys() -> None:
    quotes = {s: Quote(D(100), LAST) for s in ALL}
    known = instruments()
    del known["NEW2"]
    the_state = held(BOOK, open_orders=(buy("NEW2"),), instruments=known, quotes=quotes)
    assert_buy_rejected(buy("NEW"), the_state, "charges_unknown")


# --- capital ceiling ----------------------------------------------------------------------------


@pytest.mark.parametrize(("graduated", "ceiling"), [(False, 25000), (True, 100000)])
def test_live_capital_ceiling(graduated: bool, ceiling: int) -> None:
    live = state(mode="live", graduated=graduated, cash=D(1000000))
    result = check(starter(100), live)
    spent = sum(100 * v.quantity for part in (result.approved, result.trimmed) for v in part)
    assert ceiling * 0.9 < spent <= ceiling
    assert "max_live_capital" in result.trimmed[0].reasons


def test_an_unknown_mode_blocks_buys() -> None:
    assert_buy_rejected(buy("NEW"), held(BOOK, mode="backtest"), "unknown_mode")


# --- flags --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "flag_check",
    [
        None,
        replace(flags(), trade_date=LAST),
        replace(flags(), names=BLOCKING_FLAGS - {"irp"}),
        replace(flags(), universe=frozenset(STOCKS)),
    ],
)
def test_missing_flag_data_blocks_buys_not_exits(flag_check: FlagCheck | None) -> None:
    the_state = held(BOOK, flags=flag_check)
    assert_buy_rejected(buy("NEW"), the_state, "flags_unknown")
    assert_exit_passes(the_state)


def test_a_flagged_name_is_not_bought_but_can_be_sold() -> None:
    the_state = held(BOOK, flags=flags(frozenset({"NEW", "S00"})))
    assert_buy_rejected(buy("NEW"), the_state, "surveillance_flag")
    assert_exit_passes(the_state)


def test_the_blocking_flags_are_reg_ind_names() -> None:
    assert {*FLAG_NAMES.values(), "status", "series"} >= BLOCKING_FLAGS
    assert {
        "gsm_stage",
        "asm_long_term",
        "asm_short_term",
        "irp",
        "status",
        "series",
    } <= BLOCKING_FLAGS


# --- averaging down -----------------------------------------------------------------------------


@pytest.mark.parametrize("cost", [D("100.01"), D(120), None, D(0), D("NaN")])
def test_no_averaging_down(cost: Decimal | None) -> None:
    the_state = held(BOOK, holdings={"S00": Position(500, cost)}, cash=D(950000))
    assert_buy_rejected(buy("S00"), the_state, "no_averaging_down")
    assert_exit_passes(the_state)  # an exit at a loss always goes


def test_a_lower_limit_price_than_cost_is_also_averaging_down() -> None:
    the_state = held(BOOK, holdings={s: Position(500, D("99.5")) for s in BOOK})
    assert_buy_rejected(buy("S00", limit_price=D(99)), the_state, "no_averaging_down")


# --- disaster stop ------------------------------------------------------------------------------


@pytest.mark.parametrize("atr", [None, {}, {"NEW": float("nan")}, {"NEW": 0.0}])
def test_a_buy_needs_an_atr_for_its_disaster_stop(atr: dict[str, float] | None) -> None:
    the_state = held(BOOK, atr=atr)
    assert_buy_rejected(buy("NEW"), the_state, "no_atr_for_disaster_stop")
    assert_exit_passes(the_state)


def test_the_disaster_stop_uses_the_configured_values() -> None:
    cfg = CONFIG.disaster_stop
    assert (cfg.atr_days, float(cfg.atr_multiple)) == (stops.ATR_DAYS, stops.ATR_MULTIPLE)
    assert float(cfg.min_distance) == stops.MIN_DISTANCE
    assert float(cfg.max_distance) == stops.MAX_DISTANCE
    assert gate.disaster_stop_for(100.0, 1.0, CONFIG) == pytest.approx(88.0)
    assert gate.disaster_stop_for(100.0, 5.0, CONFIG) == pytest.approx(85.0)
    assert gate.disaster_stop_for(100.0, 50.0, CONFIG) == pytest.approx(75.0)


# --- rebalance rules never block at the gate ----------------------------------------------------


def test_the_tax_hold_and_no_trade_band_live_in_construction_not_here() -> None:
    portfolio = PortfolioConfig.load()
    assert portfolio.tax_hold_days == CONFIG.rebalance.tax_aware_hold_days
    assert_exit_passes(held(BOOK))  # a winner near 12 months, any size of trade
    assert one(check([sell("S00", 1)], held(BOOK))).quantity == 1


# --- order rate ---------------------------------------------------------------------------------


def test_two_orders_a_second() -> None:
    at = lambda ms: NOW + timedelta(milliseconds=ms)  # noqa: E731
    assert gate.may_send([], NOW, CONFIG)
    assert gate.may_send([at(-100)], NOW, CONFIG)
    assert not gate.may_send([at(-100), at(-200)], NOW, CONFIG)
    assert gate.may_send([at(-1000), at(-200)], NOW, CONFIG)
    assert not gate.may_send([at(500)], NOW, CONFIG)  # a clock gone backwards
    assert not gate.may_send([NOW.replace(tzinfo=None)], NOW, CONFIG)
    assert not gate.may_send([], NOW.replace(tzinfo=None), CONFIG)


# --- drawdown ladder ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("equity", "rung"),
    [
        ("90001", None),
        ("90000", "alert_and_review"),
        ("85000", "halve_exposure"),
        ("80000", "kill_switch"),
        ("110000", None),
    ],
)
def test_the_ladder_rungs(equity: str, rung: str | None) -> None:
    assert gate.ladder_rung(D(equity), D(100000), CONFIG) == rung


def test_alert_rung_still_trades() -> None:
    the_state = held(BOOK, equity_peak=D(1110000))  # 9.9%+
    assert one(check([buy("NEW")], the_state)).quantity == 100


def test_fifteen_percent_drawdown_halves_exposure() -> None:
    the_state = held(BOOK, equity_peak=D(1190000))  # 16% down, 80% invested
    assert_buy_rejected(buy("NEW"), the_state, "drawdown_halve_exposure")
    assert_exit_passes(the_state)
    assert one(check([buy(SAFE)], the_state)).quantity == 100
    light = held(STOCKS[:15], quantity=300, equity_peak=D(1190000))  # 45% invested: 5% of room
    assert one(check([buy("NEW", 900)], light)).quantity == 500


def test_twenty_percent_drawdown_acts_as_the_kill_switch() -> None:
    the_state = held(BOOK, equity_peak=D(1250000))
    assert_buy_rejected(buy("NEW"), the_state, "kill_switch_halted")
    assert_exit_passes(the_state)


@pytest.mark.parametrize("peak", [None, D(0), D("NaN")])
def test_unknown_peak_blocks_buys_not_exits(peak: Decimal | None) -> None:
    the_state = held(BOOK, equity_peak=peak)
    assert_buy_rejected(buy("NEW"), the_state, "unknown_drawdown")
    assert_exit_passes(the_state)


# --- kill switch --------------------------------------------------------------------------------


HALTED = KillStatus(halted=True, reason="manual")


@pytest.mark.parametrize(
    "changes",
    [
        {"kill": HALTED},
        {"kill": None},
        {"order_errors": 3},
        {"order_errors": None},
        {"order_errors": -1},
    ],
)
def test_when_halted_only_exits_and_the_move_to_the_safe_etf(changes: dict[str, Any]) -> None:
    the_state = held(BOOK, **changes)
    assert_buy_rejected(buy("NEW"), the_state, "kill_switch_halted")
    assert_buy_rejected(buy("NEW", origin="kill_switch"), the_state, "kill_switch_halted")
    assert_buy_rejected(buy(SAFE), the_state, "kill_switch_halted")
    assert_exit_passes(the_state)
    assert one(check([buy(SAFE, origin="kill_switch")], the_state)).quantity == 100


def test_two_order_errors_do_not_halt() -> None:
    assert one(check([buy("NEW")], held(BOOK, order_errors=2))).quantity == 100


def test_the_move_to_the_safe_etf_ignores_buy_limits_but_not_cash() -> None:
    the_state = state(
        kill=HALTED,
        turnover_used=None,
        equity_peak=None,
        covariance=None,
        flags=None,
        atr=None,
        cash=D(100000),
    )
    verdict = one(check([buy(SAFE, 5000, origin="kill_switch")], the_state))
    assert 0 < verdict.quantity < 1000 and verdict.reasons == ("no_leverage",)
    assert_buy_rejected(
        buy(SAFE, origin="kill_switch"), state(kill=HALTED, cash=None), "no_leverage"
    )


# --- properties ---------------------------------------------------------------------------------


@settings(deadline=None, max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(
    quantities=st.lists(st.integers(1, 20000), min_size=17, max_size=17),
    cash=st.integers(0, 10**6),
    used=st.integers(0, 300000),
    prices=st.lists(st.integers(9800, 10200), min_size=17, max_size=17),
)
def test_approved_orders_never_break_a_money_limit(
    quantities: list[int], cash: int, used: int, prices: list[int]
) -> None:
    holdings = {s: Position(300, D(90)) for s in STOCKS[:15]}
    the_state = state(holdings=holdings, cash=D(cash), turnover_used=D(used), equity_peak=D(1))
    symbols = [*STOCKS[:17]]
    orders = [
        Order(s, "buy", q, D(p) / 100) for s, q, p in zip(symbols, quantities, prices, strict=True)
    ]
    result = check(orders, the_state)
    passed = [v for part in (result.approved, result.trimmed) for v in part]
    equity = D(cash) + 15 * 30000
    value = {v.order.symbol: v.quantity * v.order.limit_price for v in passed}
    assert all(0 < v.quantity <= v.order.quantity for v in passed)
    for symbol, amount in value.items():
        assert amount + (30000 if symbol in holdings else 0) <= equity / 10
    for sector in range(5):
        names = [s for i, s in enumerate(STOCKS) if i % 5 == sector]
        added = sum(value.get(s, D(0)) for s in names)
        assert not added or added + 30000 * len(set(names) & set(holdings)) <= equity * D("0.3")
    assert not passed or sum(value.values()) <= equity / 4 - used
    assert sum(total_cost(v.order.symbol, v.quantity, v.order.limit_price) for v in passed) <= cash


def test_a_held_share_wrongly_labelled_an_etf_still_counts_in_its_sector() -> None:
    same = ["S00", "S05", "S10"]  # sector0, 30% of the book between them
    wrong = instruments() | {s: Instrument("etf", "sector0", D("0.40")) for s in same}
    holdings = {s: Position(100, D(90)) for s in STOCKS if int(s[1:]) % 5} | {
        s: Position(1000, D(90)) for s in same
    }
    the_state = state(holdings=holdings, cash=D(540000), instruments=wrong)
    assert "max_sector_weight" in one(check([buy("S15", 900)], the_state)).reasons


# --- the build plan (rules rewrite, fix 2) ------------------------------------------------------


def plan_of(symbols: list[str], quantity: int, *, waive: bool = False) -> gate.Build:
    return gate.Build({s: quantity for s in symbols}, waive)


def test_buying_up_to_the_plan_is_not_averaging_down() -> None:
    # held 500 at a cost of 90 (the helper), the close is 80: a top-up averages down.
    # A peak of 1 keeps the drawdown ladder out of it.
    quotes = {s: Quote(D(80), LAST) for s in ALL}
    order = buy("S00", 100, limit_price=D(80))
    assert (
        "no_averaging_down"
        in one(check([order], held(BOOK, quotes=quotes, equity_peak=D(1)))).reasons
    )
    within = held(BOOK, quotes=quotes, equity_peak=D(1), build=plan_of(["S00"], 600))
    assert one(check([order], within)).quantity == 100
    over = held(BOOK, quotes=quotes, equity_peak=D(1), build=plan_of(["S00"], 599))
    assert "no_averaging_down" in one(check([order], over)).reasons


def test_planned_names_count_toward_the_fifteen() -> None:
    first = [buy(s, 100) for s in STOCKS[:3]]
    assert not check(first, state()).approved
    planned = state(build=plan_of(STOCKS[:15], 100))
    assert len(check(first, planned).approved) == 3
    empty = state(build=plan_of(STOCKS[:15], 0))  # a planned quantity of 0 does not count
    assert not check(first, empty).approved


def test_the_turnover_limit_is_waived_only_for_planned_buys_of_a_waiving_plan() -> None:
    orders = starter(300)  # 45% of equity
    assert sum(v.quantity for v in check(orders, state()).trimmed) * 100 <= 250_000
    waived = state(build=plan_of(STOCKS[:15], 300, waive=True))
    assert len(check(orders, waived).approved) == 15
    kept = state(build=plan_of(STOCKS[:15], 300, waive=False))
    assert not check(orders, kept).approved
    beyond = state(build=plan_of(STOCKS[:15], 200, waive=True))  # asked for more than planned
    assert not check(orders, beyond).approved


# --- the -15% rung (rules rewrite, fix 7) --------------------------------------------------------


def test_the_latched_rung_holds_buys_to_half_the_running_share() -> None:
    latched = held(BOOK, rung_active=True, running_share=D("0.6"))  # recovered, not yet lifted
    assert_buy_rejected(buy("NEW"), latched, "drawdown_halve_exposure")
    empty = state(rung_active=True, running_share=D("0.6"))
    result = check([buy(s, 300) for s in STOCKS[:15]], empty)
    bought = sum(v.quantity for v in (*result.approved, *result.trimmed)) * 100
    assert 0 < bought <= 300_000


def test_the_minimum_of_names_is_suspended_while_the_rung_is_on() -> None:
    assert not check([buy("S00", 100)], state()).approved  # one name: too few
    assert check([buy("S00", 100)], state(rung_active=True)).approved


def test_an_unknown_running_share_buys_nothing_under_the_rung() -> None:
    assert not check([buy("S00", 100)], state(rung_active=True, running_share=D(0))).approved


# --- forced exits (rules rewrite, fix 12) --------------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "price", "passes"),
    [
        ("forced", "95", True),
        ("kill_switch", "95", True),
        ("forced", "94", False),
        ("strategy", "95", False),
    ],
)
def test_only_a_forced_exit_may_be_five_percent_below_the_close(
    origin: str, price: str, passes: bool
) -> None:
    result = check([sell("S00", 10, limit_price=D(price), origin=origin)], held(BOOK))
    assert bool(result.approved) is passes


def test_a_forced_buy_gets_no_wider_band() -> None:
    assert not check([buy("S00", 10, limit_price=D(105), origin="forced")], state()).approved


# --- holdings with no usable price (rules rewrite, fix 11) ---------------------------------------


def stuck_book(**changes: Any) -> GateState:
    """16 names of Rs 50,000; S00 has no quote today and is marked at Rs 65."""
    base = held(BOOK)
    assert base.quotes is not None
    quotes = {s: q for s, q in base.quotes.items() if s != "S00"}
    return replace(base, **{"quotes": quotes, "stuck": {"S00": (D(100), D(65))}, **changes})


def test_other_names_keep_trading_around_a_stuck_one() -> None:
    assert check([buy("NEW")], stuck_book()).approved


def test_a_stuck_holding_the_gate_is_not_told_about_still_stops_buys() -> None:
    assert_buy_rejected(buy("NEW"), stuck_book(stuck={}), "unpriced_holding")


def test_a_stressed_book_buys_nothing() -> None:
    assert_buy_rejected(buy("NEW"), stuck_book(stressed=True), "unpriced_book")


# -- prices unchecked for too long (owner decision 2026-12-31) ----------------------------------


@pytest.mark.parametrize("unchecked", [0, 4])
def test_four_unchecked_sessions_change_nothing(unchecked: int) -> None:
    book = held(BOOK, unchecked_sessions=unchecked)
    result = gate.check([buy("NEW"), sell("S00")], book)
    assert not result.rejected


@pytest.mark.parametrize("unchecked", [5, 30, None, -1])
def test_after_five_unchecked_sessions_nothing_is_bought_or_sold(unchecked: int | None) -> None:
    book = held(BOOK, unchecked_sessions=unchecked)
    orders = [buy("NEW"), sell("S00"), sell("S01", origin=gate.FORCED_ORIGIN)]
    result = gate.check(orders, book)
    assert not result.approved and not result.trimmed
    assert all("unchecked_prices" in v.reasons for v in result.rejected)


def test_a_kill_still_sells_while_prices_are_unchecked() -> None:
    """A drawdown or manual halt is its own rule: the backstop is not one."""
    halted = KillStatus(True, "manual: x", "h", triggers=frozenset({"manual"}))
    book = held(BOOK, unchecked_sessions=9, kill=halted)
    verdict = one(gate.check([sell("S00", origin=gate.KILL_ORIGIN)], book))
    assert verdict.quantity == 100


def test_a_stuck_name_counts_at_its_full_price_against_caps_and_at_its_mark_in_equity() -> None:
    """Sector0 is S00 (1,800 shares, stuck, last 100, marked 65) and S05, S10, S15. Equity is
    Rs 937,000, so 30% is 281,100 against 270,000 held at full price: room for 111 shares."""
    holdings = {s: Position(1800 if s == "S00" else 300, D(90)) for s in BOOK}
    quotes = {s: Quote(D(100), LAST) for s in ALL if s != "S00"}
    book = state(holdings=holdings, cash=D("370000"), quotes=quotes, stuck={"S00": (D(100), D(65))})
    assert one(gate.check([buy("S05", 300)], book)).quantity == 111
