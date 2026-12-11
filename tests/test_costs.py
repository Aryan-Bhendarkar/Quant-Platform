"""Costs and capital-gains tax: must match Angel One's calculator to the paisa.

The three golden cases in `tests/fixtures/angel_one_charges.json` were computed from the current
NSE and SEBI rates (ADR 0015) and must also match what Angel One's brokerage calculator shows for
the same inputs.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from qp.validation.costs import (
    Charges,
    CostsConfig,
    CostsError,
    Trade,
    charges,
    tax,
)

FIXTURES = Path(__file__).parent / "fixtures" / "angel_one_charges.json"
SEGMENT = "NSE_EQ_DELIVERY"


# ---------------------------- golden cases ----------------------------------


def _golden_cases() -> list[dict[str, object]]:
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))
    return data["cases"]  # type: ignore[no-any-return]


@pytest.mark.parametrize("case", _golden_cases(), ids=lambda c: c["name"])
def test_matches_angel_one_calculator_to_the_paisa(case: dict[str, object]) -> None:
    result = charges(
        side=case["side"],  # type: ignore[arg-type]
        qty=case["qty"],  # type: ignore[arg-type]
        price=Decimal(case["price"]),  # type: ignore[arg-type]
        segment=case["segment"],  # type: ignore[arg-type]
        on_date=date.fromisoformat(case["on_date"]),  # type: ignore[arg-type]
    )
    expected = case["expected"]  # type: ignore[index]
    for field in ("brokerage", "stt", "stamp_duty", "exchange_fee", "sebi_fee", "gst", "total"):
        assert getattr(result, field) == Decimal(expected[field]), (  # type: ignore[index]
            f"{case['name']}: {field} differs"  # type: ignore[index]
        )


def test_total_equals_sum_of_lines() -> None:
    result = charges("buy", 100, Decimal("1500"), SEGMENT, date(2026, 11, 10))
    expected_total = (
        result.brokerage
        + result.stt
        + result.stamp_duty
        + result.exchange_fee
        + result.sebi_fee
        + result.gst
    )
    assert result.total == expected_total


# ---------------------------- rule checks -----------------------------------


def test_stt_both_sides_on_delivery() -> None:
    buy = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    sell = charges("sell", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    assert buy.stt > 0
    assert sell.stt > 0
    assert buy.stt == sell.stt  # same 0.1% rate


def test_stamp_duty_on_buy_only() -> None:
    buy = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    sell = charges("sell", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    assert buy.stamp_duty > 0
    assert sell.stamp_duty == Decimal("0.00")


def test_gst_applies_to_brokerage_exchange_and_sebi_only() -> None:
    result = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    base = result.brokerage + result.exchange_fee + result.sebi_fee
    assert result.gst == (base * Decimal("0.18")).quantize(Decimal("0.01"))


def test_dated_rate_table_picks_pre_cut_exchange_fee() -> None:
    before = charges("buy", 100, Decimal("1000"), SEGMENT, date(2024, 9, 30))
    after = charges("buy", 100, Decimal("1000"), SEGMENT, date(2024, 10, 1))
    assert before.exchange_fee > after.exchange_fee


def test_date_before_any_coverage_raises() -> None:
    with pytest.raises(CostsError, match=r"no .* rate"):
        charges("buy", 100, Decimal("1000"), SEGMENT, date(2005, 1, 3))


def test_unknown_segment_raises() -> None:
    with pytest.raises(CostsError, match="segment"):
        charges("buy", 100, Decimal("1000"), "NSE_FO", date(2026, 11, 10))


def test_unknown_side_raises() -> None:
    with pytest.raises(CostsError, match="side"):
        charges("short", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))  # type: ignore[arg-type]


def test_zero_quantity_raises() -> None:
    with pytest.raises(CostsError, match="qty"):
        charges("buy", 0, Decimal("1000"), SEGMENT, date(2026, 11, 10))


def test_negative_price_raises() -> None:
    with pytest.raises(CostsError, match="price"):
        charges("buy", 100, Decimal("-1"), SEGMENT, date(2026, 11, 10))


# ---------------------------- property tests --------------------------------


money = st.decimals(
    min_value=Decimal("0.05"), max_value=Decimal("100000"), places=2, allow_nan=False
)
qty = st.integers(min_value=1, max_value=1_000_000)
side = st.sampled_from(["buy", "sell"])
on = st.dates(min_value=date(2024, 10, 1), max_value=date(2030, 12, 31))


@given(side=side, qty=qty, price=money, on_date=on)
def test_charges_are_non_negative(side: str, qty: int, price: Decimal, on_date: date) -> None:
    result = charges(side, qty, price, SEGMENT, on_date)
    for field in ("brokerage", "stt", "stamp_duty", "exchange_fee", "sebi_fee", "gst", "total"):
        assert getattr(result, field) >= 0


@given(side=side, qty=qty, price=money, on_date=on)
def test_charges_grow_with_quantity(side: str, qty: int, price: Decimal, on_date: date) -> None:
    small = charges(side, qty, price, SEGMENT, on_date)
    big = charges(side, qty + 1, price, SEGMENT, on_date)
    assert big.total >= small.total


@given(qty=qty, price=money, on_date=on)
def test_round_trip_is_positive(qty: int, price: Decimal, on_date: date) -> None:
    # STT is 10 bps of turnover; it rounds to zero paisa only for a sub-₹10 order.
    # Any realistic lot clears that threshold.
    assume(price * Decimal(qty) >= Decimal("10"))
    buy = charges("buy", qty, price, SEGMENT, on_date)
    sell = charges("sell", qty, price, SEGMENT, on_date)
    assert buy.total + sell.total > 0


@given(side=side, qty=qty, price=money, on_date=on)
def test_every_line_is_two_decimals(side: str, qty: int, price: Decimal, on_date: date) -> None:
    result = charges(side, qty, price, SEGMENT, on_date)
    for field in ("brokerage", "stt", "stamp_duty", "exchange_fee", "sebi_fee", "gst", "total"):
        value: Decimal = getattr(result, field)
        assert -value.as_tuple().exponent == 2, f"{field}={value} is not quantised to paisa"


# ---------------------------- tax function ----------------------------------


def _trade(buy_date: date, sell_date: date, qty: int, buy_price: str, sell_price: str) -> Trade:
    return Trade(
        symbol="ANY",
        buy_date=buy_date,
        sell_date=sell_date,
        qty=qty,
        buy_price=Decimal(buy_price),
        sell_price=Decimal(sell_price),
    )


def test_stcg_at_20_percent_current_rate() -> None:
    # Bought 2025-10-01, sold 2026-01-01 (92 days — short term). Gain = 50000.
    trades = [_trade(date(2025, 10, 1), date(2026, 1, 1), 100, "1000", "1500")]
    result = tax(trades)["2025-26"]
    assert result.stcg_gain == Decimal("50000.00")
    assert result.stcg_tax == Decimal("10000.00")
    assert result.ltcg_gain == Decimal("0.00")


def test_ltcg_applies_fy_wide_exemption_of_125k() -> None:
    # Two long-term sales in FY 2025-26, total gain 150000, exemption 125000, taxed on 25000.
    trades = [
        _trade(date(2024, 5, 1), date(2025, 8, 15), 100, "800", "1600"),  # LT, gain 80000
        _trade(date(2024, 8, 1), date(2026, 2, 10), 100, "900", "1600"),  # LT, gain 70000
    ]
    result = tax(trades)["2025-26"]
    assert result.ltcg_gain == Decimal("150000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("25000.00")
    assert result.ltcg_tax == Decimal("3125.00")
    assert result.stcg_tax == Decimal("0.00")


def test_ltcg_pre_2024_act_uses_old_rate_and_exemption() -> None:
    # FY 2023-24: sold 2024-02-01 (before 2024-07-23). LTCG rate 10%, exemption 100000.
    trades = [_trade(date(2022, 6, 1), date(2024, 2, 1), 100, "500", "2500")]  # LT, gain 200000
    result = tax(trades)["2023-24"]
    assert result.ltcg_gain == Decimal("200000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("100000.00")
    assert result.ltcg_tax == Decimal("10000.00")


def test_holding_365_days_is_short_term() -> None:
    # Exactly 365 days: still ≤ 12 months per Finance Act (> 12 months is long-term).
    trades = [_trade(date(2025, 4, 1), date(2026, 4, 1), 100, "1000", "1200")]
    result = tax(trades)["2026-27"]
    assert result.stcg_gain == Decimal("20000.00")
    assert result.ltcg_gain == Decimal("0.00")


def test_holding_366_days_is_long_term() -> None:
    trades = [_trade(date(2025, 4, 1), date(2026, 4, 2), 100, "1000", "1200")]
    result = tax(trades)["2026-27"]
    assert result.ltcg_gain == Decimal("20000.00")
    assert result.stcg_gain == Decimal("0.00")


def test_fy_2024_25_splits_ltcg_by_sell_date_and_shares_fy_exemption() -> None:
    # One pre-2024-07-23 LT sell (old regime: 10%, exemption 1L), one post (new: 12.5%, 1.25L).
    # Rate per trade is picked by sell_date; FY-end (2025-03-31) exemption of 1.25L is applied to
    # the higher-rate regime first, then to the leftover regime.
    trades = [
        _trade(date(2023, 1, 1), date(2024, 6, 1), 100, "1000", "1800"),  # LT, gain 80000, OLD
        _trade(date(2023, 1, 1), date(2024, 9, 1), 100, "1000", "1700"),  # LT, gain 70000, NEW
    ]
    result = tax(trades)["2024-25"]
    assert result.ltcg_gain == Decimal("150000.00")
    # NEW regime gain 70000 fully exempted (new rate higher). OLD regime gain 80000, exemption left
    # = 125000 - 70000 = 55000 → taxable = 25000. Tax = 25000 * 10% = 2500.
    assert result.ltcg_taxable_after_exemption == Decimal("25000.00")
    assert result.ltcg_tax == Decimal("2500.00")


def test_fy_2024_25_stcg_pre_cutoff_at_15_percent() -> None:
    trades = [_trade(date(2024, 4, 1), date(2024, 6, 1), 100, "1000", "1500")]  # ST, gain 50000
    result = tax(trades)["2024-25"]
    assert result.stcg_gain == Decimal("50000.00")
    assert result.stcg_tax == Decimal("7500.00")  # 15% old rate


def test_loss_does_not_create_tax() -> None:
    trades = [_trade(date(2025, 10, 1), date(2026, 1, 1), 100, "1500", "1000")]
    result = tax(trades)["2025-26"]
    assert result.stcg_gain == Decimal("-50000.00")
    assert result.stcg_tax == Decimal("0.00")  # losses are not negative tax here


def test_trades_bucket_by_fy() -> None:
    trades = [
        _trade(date(2024, 10, 1), date(2025, 1, 1), 100, "1000", "1500"),  # FY 24-25 STCG
        _trade(date(2025, 10, 1), date(2026, 1, 1), 100, "1000", "1500"),  # FY 25-26 STCG
    ]
    result = tax(trades)
    assert "2024-25" in result
    assert "2025-26" in result
    assert result["2024-25"].stcg_gain == Decimal("50000.00")
    assert result["2025-26"].stcg_gain == Decimal("50000.00")


# ---------------------------- config loader ---------------------------------


def test_config_loads_from_default_path() -> None:
    config = CostsConfig.load()
    assert "NSE_EQ_DELIVERY" in config.segments


def test_charges_can_be_called_with_explicit_config() -> None:
    config = CostsConfig.load()
    result = charges("buy", 100, Decimal("1500"), SEGMENT, date(2026, 11, 10), config=config)
    assert isinstance(result, Charges)
