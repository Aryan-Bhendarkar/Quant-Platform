"""Paper fills cost what the backtest's fills cost (P1-09, ADR 0015 s.7)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
import yaml
from exec_helpers import (
    CASH,
    CONFIG,
    COSTS,
    ROOT,
    SAFE,
    TRADE,
    D,
    bar,
    session,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.execution.fills import cost_rates, limit_price, price_fill
from qp.execution.ledger import day_settlement
from qp.execution.paper import PaperAdapter
from qp.execution.types import AdapterRejected, Fill, GttStop, SentOrder
from qp.risk import config as risk_config
from qp.risk.config import LoadedConfig
from qp.validation.costs import charges, settlement_charges


def order(symbol: str, side: str = "buy", quantity: int = 100, limit: str = "102") -> SentOrder:
    return SentOrder(f"id-{symbol}-{side}", TRADE, symbol, side, quantity, D(limit), "t")


def test_slippage_and_floor_come_from_the_validation_config() -> None:
    raw = yaml.safe_load((ROOT / "config" / "validation.yaml").read_text(encoding="utf-8"))["costs"]
    assert cost_rates() == (
        D(str(raw["slippage_per_side"])),
        D(str(raw["conservative_total_per_side"])),
    )


@pytest.mark.parametrize(("symbol", "kind"), [("S00", "share"), (SAFE, "other_fund_unit")])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_a_fill_is_slippage_plus_charges_topped_up_to_the_floor(
    symbol: str, kind: str, side: str
) -> None:
    fill = price_fill(side, symbol, 100, 250.0, TRADE, COSTS)  # type: ignore[arg-type]
    price = D("250.375") if side == "buy" else D("249.625")
    charged = charges(side, 100, price, "NSE_EQ_DELIVERY", TRADE, COSTS, instrument=kind)  # type: ignore[arg-type]
    slippage = D("37.50")
    floor = (D("0.003") * price * 100 - charged.total - slippage).quantize(D("0.01"), ROUND_HALF_UP)
    assert (fill.price, fill.instrument) == (price, kind)
    assert fill.charges.total == charged.total
    assert fill.slippage == slippage
    assert fill.top_up == max(D(0), floor)


@settings(max_examples=200, deadline=None)
@given(
    close=st.decimals(min_value=D("1"), max_value=D("100000"), places=2),
    side=st.sampled_from(["buy", "sell"]),
)
def test_a_limit_price_is_always_inside_the_band(close: Decimal, side: str) -> None:
    price = limit_price(close, side, CONFIG)  # type: ignore[arg-type]
    band = close * CONFIG.orders.max_price_deviation_from_last_close
    assert abs(price - close) <= band
    assert price == close * (
        1 + CONFIG.orders.max_price_deviation_from_last_close * (1 if side == "buy" else -1)
    )


def test_the_broker_takes_a_client_id_once(tmp_path: Path) -> None:
    paper = PaperAdapter(tmp_path / "b.json", CASH, COSTS)
    paper.send(order("S00"))
    paper.send(order("S00"))
    paper.execute(session())
    paper.send(order("S00"))  # a late retry of a filled order
    assert paper.positions() == {"S00": 100}
    assert paper.execute(session()).fills == paper.execute(session()).fills
    assert paper.positions() == {"S00": 100}


def test_the_broker_refuses_an_order_for_a_session_already_run(tmp_path: Path) -> None:
    paper = PaperAdapter(tmp_path / "b.json", CASH, COSTS)
    paper.execute(session())
    with pytest.raises(AdapterRejected):
        paper.send(order("S01"))


def held(tmp_path: Path) -> PaperAdapter:
    paper = PaperAdapter(tmp_path / "b.json", CASH, COSTS)
    paper.send(order("S00"))
    paper.execute(session())
    paper.sync_stops({"S00": GttStop(100, 88.0, D(100))})
    return paper


@pytest.mark.parametrize(
    ("open_", "low", "level"), [("95", "87", 88.0), ("80", "79", 80.0), ("95", "88", 88.0)]
)
def test_a_stop_fills_at_the_stop_or_at_the_open_on_a_gap(
    tmp_path: Path, open_: str, low: str, level: float
) -> None:
    paper = held(tmp_path)
    day = date(2026, 12, 29)
    (fill,) = paper.execute(session(day, bars={"S00": bar("S00", open_, low)})).fills
    assert fill.price == price_fill("sell", "S00", 100, level, day, COSTS).price
    assert paper.positions() == {}
    assert paper.stops() == {}


def test_a_stop_does_not_fill_above_the_low(tmp_path: Path) -> None:
    paper = held(tmp_path)
    result = paper.execute(session(date(2026, 12, 29), bars={"S00": bar("S00", "95", "88.01")}))
    assert result.fills == ()
    assert paper.positions() == {"S00": 100}


def test_a_stop_does_not_sell_shares_bought_that_day(tmp_path: Path) -> None:
    paper = held(tmp_path)
    day = date(2026, 12, 29)
    paper.send(SentOrder("more", day, "S00", "buy", 10, D("96"), "t"))
    fills = paper.execute(session(day, bars={"S00": bar("S00", "95", "50")})).fills
    assert [(f.side, f.quantity) for f in fills] == [("buy", 10), ("sell", 100)]
    assert paper.positions() == {"S00": 10}


def test_cash_moves_by_exactly_the_fills(tmp_path: Path) -> None:
    paper = PaperAdapter(tmp_path / "b.json", CASH, COSTS)
    paper.send(order("S00"))
    fills = paper.execute(session()).fills
    assert paper.cash() == CASH + sum(f.cash_flow for f in fills)
    paper.send(SentOrder("x", date(2026, 12, 29), "S00", "sell", 100, D("98"), "t"))
    before = paper.cash()
    sold = paper.execute(session(date(2026, 12, 29))).fills
    dp = settlement_charges(1, date(2026, 12, 29), config=COSTS).total
    assert paper.cash() == before + sum(f.cash_flow for f in sold) - dp


def sold(symbol: str, isin: str, side: str = "sell") -> Fill:
    priced = price_fill(side, symbol, 1, 100.0, TRADE, COSTS)  # type: ignore[arg-type]
    return Fill(
        f"{symbol}-{side}", "c", TRADE, symbol, isin, side, 1, priced.price, priced.slippage,
        priced.top_up, priced.charges, priced.instrument, "order",
    )  # fmt: skip


def test_dp_is_charged_per_isin_sold_not_per_order() -> None:
    fills = [sold("A", "IN1"), sold("A", "IN1"), sold("B", "IN2"), sold("C", "IN3", "buy")]
    assert day_settlement(fills, TRADE, COSTS).total == D("47.20")


def test_a_buy_is_cut_to_the_cash_held(tmp_path: Path) -> None:
    paper = PaperAdapter(tmp_path / "b.json", D("1000"), COSTS)
    paper.send(order("S00", quantity=100))
    result = paper.execute(session())
    assert [f.quantity for f in result.fills] == [9]
    assert result.expired == {"id-S00-buy": "no_cash"}
    assert paper.cash() >= 0


@pytest.mark.parametrize(
    ("side", "open_", "low", "high", "level"),
    [
        ("buy", "101", "100", "103", 101.0),  # the open is inside the limit
        ("buy", "103", "101", "104", 102.0),  # it gaps over, the range comes back
        ("buy", "103", "102", "104", 102.0),
        ("buy", "103", "102.01", "104", None),
        ("sell", "99", "97", "99", 99.0),
        ("sell", "97", "96", "99", 98.0),
        ("sell", "97", "96", "97.99", None),
    ],
)
def test_a_limit_order_fills_as_in_the_backtest(  # noqa: PLR0917 (one case's facts)
    tmp_path: Path, side: str, open_: str, low: str, high: str, level: float | None
) -> None:
    paper = held(tmp_path)
    day = date(2026, 12, 29)
    limit = "102" if side == "buy" else "98"
    paper.send(SentOrder("x", day, "S00", side, 10, D(limit), "t"))
    today = bar("S00", open_, low, high=D(high))
    result = paper.execute(session(day, bars={"S00": today}))
    if level is None:
        assert result.fills == ()
        assert result.expired == {"x": "limit_not_reached"}
    else:
        (fill,) = result.fills
        assert fill.price == price_fill(side, "S00", 10, level, day, COSTS).price  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("side", "limit", "open_", "level"),
    [("buy", "102", "52", 51.0), ("sell", "98", "48", None), ("sell", "98", "49", 49.0)],
)
def test_on_a_split_day_the_limit_is_in_the_new_shares(
    tmp_path: Path, side: str, limit: str, open_: str, level: float | None
) -> None:
    paper = held(tmp_path)
    day = date(2026, 12, 29)
    paper.send(SentOrder("x", day, "S00", side, 10, D(limit), "t"))
    today = bar("S00", open_, "50" if side == "buy" else open_, ratio=D(2))
    fills = paper.execute(session(day, bars={"S00": today})).fills
    ordered = [f for f in fills if f.client_id == "x"]
    if level is None:
        assert ordered == []
    else:
        (fill,) = ordered
        assert fill.quantity == 10
        assert fill.price == price_fill(side, "S00", 10, level, day, COSTS).price  # type: ignore[arg-type]


def test_a_new_paper_broker_starts_with_the_paper_capital(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = LoadedConfig(CONFIG, "c", datetime.now(UTC))
    monkeypatch.setattr(risk_config, "load", lambda: loaded)
    assert PaperAdapter(tmp_path / "b.json", None, COSTS).cash() == D(1_000_000)
