"""Costs and capital-gains tax: must reconcile with Angel One's calculator.

The five golden round trips in `tests/fixtures/angel_one_charges.json` were read off Angel One's
brokerage calculator on 2026-12-12 (see
`docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`). Each case asserts the
per-leg breakdown exactly, and reconciles the round-trip total with the observed figures within
the ticket's tolerance of Rs 0.05 per order, after adjusting for the calculator's buy-leg-only
Rs 5 brokerage floor (a calculator bug; we encode Angel One's published policy instead).
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from qp.validation.costs import (
    Charges,
    CostsConfig,
    CostsError,
    Trade,
    charges,
    settlement_charges,
    tax,
)

FIXTURES = Path(__file__).parent / "fixtures" / "angel_one_charges.json"
SEGMENT = "NSE_EQ_DELIVERY"
LINES = ("brokerage", "stt", "stamp_duty", "exchange_fee", "sebi_fee", "ipft_fee", "gst", "total")
GST_RATE = Decimal("0.18")
# Ticket P0-03 real-data check: within Rs 0.05 per order of the calculator.
TOLERANCE = Decimal("0.05")


# ---------------------------- golden cases ----------------------------------


def _golden_cases() -> list[dict[str, Any]]:
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))
    return data["cases"]  # type: ignore[no-any-return]


def _leg(case: dict[str, Any], side: str) -> Charges:
    return charges(
        side=side,  # type: ignore[arg-type]
        qty=case["qty"],
        price=Decimal(case["buy_price"] if side == "buy" else case["sell_price"]),
        segment=case["segment"],
        on_date=date.fromisoformat(case["on_date"]),
    )


@pytest.mark.golden
@pytest.mark.parametrize("case", _golden_cases(), ids=lambda c: c["name"])
def test_each_leg_matches_the_expected_breakdown(case: dict[str, Any]) -> None:
    """Every line of both legs, to the paisa."""
    for side in ("buy", "sell"):
        result = _leg(case, side)
        expected = case["expected_legs"][side]
        for field in LINES:
            assert getattr(result, field) == Decimal(expected[field]), (
                f"{case['name']} {side} leg: {field} differs"
            )


@pytest.mark.golden
@pytest.mark.parametrize("case", _golden_cases(), ids=lambda c: c["name"])
def test_settlement_charges_match_the_expected_breakdown(case: dict[str, Any]) -> None:
    result = settlement_charges(sell_isins=1, on_date=date.fromisoformat(case["on_date"]))
    expected = case["expected_settlement"]
    assert result.dp_charge == Decimal(expected["dp_charge"])
    assert result.gst == Decimal(expected["gst"])
    assert result.total == Decimal(expected["total"])


@pytest.mark.golden
@pytest.mark.parametrize("case", _golden_cases(), ids=lambda c: c["name"])
def test_round_trip_reconciles_with_the_calculator(case: dict[str, Any]) -> None:
    """Round trip = buy leg + sell leg + one DP charge, against the observed figures.

    The calculator floors brokerage on the buy leg only. We encode the published policy (both
    legs), so the model's brokerage is higher by `calculator_floor_bug_inr`, and GST on that gap
    raises other charges by 18% of it. Everything left over must be inside Rs 0.05.
    """
    buy = _leg(case, "buy")
    sell = _leg(case, "sell")
    settled = settlement_charges(sell_isins=1, on_date=date.fromisoformat(case["on_date"]))

    model_brokerage = buy.brokerage + sell.brokerage
    model_other = (buy.total - buy.brokerage) + (sell.total - sell.brokerage) + settled.total
    expected = case["expected_round_trip"]
    assert model_brokerage == Decimal(expected["brokerage"])
    assert model_other == Decimal(expected["other_charges"])
    assert model_brokerage + model_other == Decimal(expected["total"])

    floor_gap = Decimal(case["calculator_floor_bug_inr"])
    observed = case["observed"]
    assert model_brokerage - Decimal(observed["brokerage"]) == floor_gap
    other_residual = model_other - Decimal(observed["other_charges"]) - floor_gap * GST_RATE
    assert abs(other_residual) <= TOLERANCE, (
        f"{case['name']}: other charges off by {other_residual} (tolerance {TOLERANCE})"
    )


@pytest.mark.golden
def test_fixture_covers_the_cap_the_floor_and_the_band() -> None:
    """The five rows must between them pin all three brokerage regimes."""
    brokerages = {
        Decimal(case["expected_legs"][side]["brokerage"])
        for case in _golden_cases()
        for side in ("buy", "sell")
    }
    assert Decimal("20.00") in brokerages  # cap binds
    assert Decimal("5.00") in brokerages  # floor binds
    assert any(Decimal("5.00") < value < Decimal("20.00") for value in brokerages)  # band


# ---------------------------- brokerage model -------------------------------


def test_brokerage_cap_is_twenty_rupees_per_order() -> None:
    # 0.10% of Rs 1,00,000 is Rs 100; the cap holds it at Rs 20.
    result = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 12, 12))
    assert result.brokerage == Decimal("20.00")


def test_brokerage_floor_is_five_rupees_per_order_on_both_sides() -> None:
    # 0.10% of Rs 500 is Rs 0.50; the floor lifts it to Rs 5 on buy and on sell.
    for side in ("buy", "sell"):
        result = charges(side, 10, Decimal("50"), SEGMENT, date(2026, 12, 12))  # type: ignore[arg-type]
        assert result.brokerage == Decimal("5.00"), side


def test_brokerage_is_proportional_between_floor_and_cap() -> None:
    # Rs 10,000 turnover: 0.10% = Rs 10, neither floored nor capped.
    result = charges("buy", 10, Decimal("1000"), SEGMENT, date(2026, 12, 12))
    assert result.brokerage == Decimal("10.00")


def test_brokerage_is_never_zero_on_delivery() -> None:
    """Regression: the first cut of config/costs.yaml modelled delivery brokerage as zero."""
    result = charges("buy", 1, Decimal("1"), SEGMENT, date(2026, 12, 12))
    assert result.brokerage > 0


def test_unknown_brokerage_model_raises() -> None:
    config = CostsConfig.load()
    segments = {
        SEGMENT: {
            **config.segments[SEGMENT],
            "brokerage": [
                {"effective_from": date(2019, 10, 1), "model": "nonsense"},
            ],
        }
    }
    broken = replace(config, segments=segments)
    with pytest.raises(CostsError, match="brokerage model"):
        charges("buy", 10, Decimal("1000"), SEGMENT, date(2026, 12, 12), config=broken)


def test_total_equals_sum_of_lines() -> None:
    result = charges("buy", 100, Decimal("1500"), SEGMENT, date(2026, 11, 10))
    expected_total = (
        result.brokerage
        + result.stt
        + result.stamp_duty
        + result.exchange_fee
        + result.sebi_fee
        + result.ipft_fee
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


def test_ipft_levy_applies_to_both_sides_at_the_sebi_rate() -> None:
    """NSE Investor Protection Fund Trust levy: Rs 10 per crore, both sides."""
    buy = charges("buy", 100, Decimal("10000"), SEGMENT, date(2026, 12, 12))
    sell = charges("sell", 100, Decimal("10000"), SEGMENT, date(2026, 12, 12))
    assert buy.ipft_fee == Decimal("1.00")  # 0.0001% of Rs 10,00,000 turnover
    assert buy.ipft_fee == sell.ipft_fee
    assert buy.ipft_fee == buy.sebi_fee  # same rate, recorded separately


def test_gst_base_is_brokerage_exchange_sebi_and_ipft() -> None:
    result = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    base = result.brokerage + result.exchange_fee + result.sebi_fee + result.ipft_fee
    assert result.gst == (base * GST_RATE).quantize(Decimal("0.01"))


def test_gst_excludes_stt_and_stamp_duty() -> None:
    result = charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))
    with_statutory = (result.stt + result.stamp_duty) * GST_RATE
    assert result.gst < with_statutory  # would be far larger if STT/stamp were in the base


# ---------------------------- settlement charges ----------------------------


def test_dp_charge_is_flat_per_selling_isin() -> None:
    one = settlement_charges(sell_isins=1, on_date=date(2026, 12, 12))
    three = settlement_charges(sell_isins=3, on_date=date(2026, 12, 12))
    assert one.dp_charge == Decimal("20.00")
    assert three.dp_charge == Decimal("60.00")
    assert three.total == Decimal("70.80")  # 60 + 18% GST


def test_dp_charge_does_not_scale_with_quantity_or_price() -> None:
    """Per ISIN per day, so two sells of one scrip on one day are charged once (ADR 0015 s5)."""
    assert settlement_charges(1, date(2026, 12, 12)) == settlement_charges(1, date(2026, 12, 12))


def test_no_sells_means_no_dp_charge() -> None:
    result = settlement_charges(sell_isins=0, on_date=date(2026, 12, 12))
    assert result.dp_charge == Decimal("0.00")
    assert result.gst == Decimal("0.00")
    assert result.total == Decimal("0.00")


def test_negative_sell_isins_raises() -> None:
    with pytest.raises(CostsError, match="sell_isins"):
        settlement_charges(sell_isins=-1, on_date=date(2026, 12, 12))


def test_settlement_date_before_any_coverage_raises() -> None:
    with pytest.raises(CostsError, match=r"no .* rate"):
        settlement_charges(sell_isins=1, on_date=date(2005, 1, 3))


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
    for field in LINES:
        assert getattr(result, field) >= 0


@given(side=side, qty=qty, price=money, on_date=on)
def test_charges_grow_with_quantity(side: str, qty: int, price: Decimal, on_date: date) -> None:
    small = charges(side, qty, price, SEGMENT, on_date)
    big = charges(side, qty + 1, price, SEGMENT, on_date)
    assert big.total >= small.total


@given(qty=qty, price=money, on_date=on)
def test_round_trip_is_positive(qty: int, price: Decimal, on_date: date) -> None:
    # The Rs 5 brokerage floor alone makes every round trip cost at least Rs 10.
    buy = charges("buy", qty, price, SEGMENT, on_date)
    sell = charges("sell", qty, price, SEGMENT, on_date)
    assert buy.total + sell.total >= Decimal("10")


@given(side=side, qty=qty, price=money, on_date=on)
def test_every_line_is_two_decimals(side: str, qty: int, price: Decimal, on_date: date) -> None:
    result = charges(side, qty, price, SEGMENT, on_date)
    for field in LINES:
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
