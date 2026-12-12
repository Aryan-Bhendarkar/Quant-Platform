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
from inspect import signature
from pathlib import Path
from typing import Any

import pytest
import yaml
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


def test_dp_charge_is_linear_in_isin_count_and_blind_to_order_size() -> None:
    """Per ISIN per day: not per order, not per share, not per rupee (ADR 0015 s5).

    What this can assert is the signature and the arithmetic: the charge takes no qty and no
    price, so it cannot vary with them, and n ISINs cost n times one. What it *cannot* assert is
    the property that matters downstream — that a caller holding two sells of one scrip on one day
    passes `sell_isins=1` rather than 2. Nothing in the repo aggregates fills yet, so that
    property belongs to whoever builds the fills ledger; it is an acceptance criterion on P1-09.
    An earlier version of this test pretended to cover it by comparing two identical calls.
    """
    day = date(2026, 12, 12)
    one = settlement_charges(sell_isins=1, on_date=day)
    two = settlement_charges(sell_isins=2, on_date=day)
    five = settlement_charges(sell_isins=5, on_date=day)

    assert one.total == Decimal("23.60")  # Rs 20 + 18% GST
    assert two.total == Decimal("47.20")
    assert two.dp_charge == 2 * one.dp_charge
    assert five.dp_charge == 5 * one.dp_charge

    # The charge cannot see order size: there is no parameter for it. The contrast is with
    # charges(), where turnover does move the total.
    assert "qty" not in signature(settlement_charges).parameters
    assert "price" not in signature(settlement_charges).parameters
    big = charges("sell", 10_000, Decimal("2500"), SEGMENT, day)
    small = charges("sell", 1, Decimal("50"), SEGMENT, day)
    assert big.total > small.total


def test_settlement_gst_comes_from_the_named_segment() -> None:
    """Regression: the GST block must not be read from whichever segment is first in the YAML.

    ADR 0015 s4 anticipates more segments. A decoy segment placed first in insertion order -- which
    is exactly what the old `next(iter(cfg.segments.values()))` consumed -- must not change the DP
    charge's GST.
    """
    config = CostsConfig.load()
    real = config.segments[SEGMENT]
    decoy = {
        **real,
        "gst": [{"effective_from": date(2017, 7, 1), "rate": 0.99, "applies_to": ["brokerage"]}],
    }
    with_decoy = replace(config, segments={"ZZ_DECOY": decoy, SEGMENT: real})

    result = settlement_charges(1, date(2026, 12, 12), config=with_decoy)
    assert result.gst == Decimal("3.60")  # 18% of Rs 20, not the decoy's 99%

    # ...and asking for the decoy explicitly does use its rate, so the lookup is really by name.
    decoyed = settlement_charges(1, date(2026, 12, 12), segment="ZZ_DECOY", config=with_decoy)
    assert decoyed.gst == Decimal("19.80")


def test_gst_block_with_an_unknown_component_raises() -> None:
    """Regression: a typo in `applies_to` used to be filtered out, quietly cutting the GST base."""
    config = CostsConfig.load()
    real = config.segments[SEGMENT]
    typo = {
        **real,
        "gst": [
            {
                "effective_from": date(2017, 7, 1),
                "rate": 0.18,
                "applies_to": ["brokerage", "transaction_fee", "sebi_fee", "ipft_fee"],
            }
        ],
    }
    broken = replace(config, segments={SEGMENT: typo})
    with pytest.raises(CostsError, match="transaction_fee"):
        charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 12, 12), config=broken)


def test_gst_block_without_applies_to_raises() -> None:
    config = CostsConfig.load()
    real = config.segments[SEGMENT]
    bare = {**real, "gst": [{"effective_from": date(2017, 7, 1), "rate": 0.18}]}
    broken = replace(config, segments={SEGMENT: bare})
    with pytest.raises(CostsError, match="applies_to"):
        charges("buy", 100, Decimal("1000"), SEGMENT, date(2026, 12, 12), config=broken)


def test_dp_block_without_gst_applies_raises() -> None:
    """Regression: an omitted `gst_applies` used to charge Rs 20 with no GST instead of raising."""
    config = CostsConfig.load()
    broken = replace(
        config,
        dp_charge=[{"effective_from": date(2019, 10, 1), "per_sell_isin_inr": 20.00}],
    )
    with pytest.raises(CostsError, match="gst_applies"):
        settlement_charges(1, date(2026, 12, 12), config=broken)


def test_settlement_unknown_segment_raises() -> None:
    with pytest.raises(CostsError, match="segment"):
        settlement_charges(1, date(2026, 12, 12), segment="NSE_FO")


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


# The dated table starts later than the price history, so the model cannot price an old trade.
# Earliest block per component: exchange_fee 2023-07-01 (the binding one), stamp_duty 2020-07-01,
# brokerage and dp_charge 2019-10-01, gst 2017-07-01, stt 2013-06-01, sebi_fee and ipft_fee
# 2013-04-01. Until the table is backfilled from circulars (ticket P0-16), any backtest that
# reaches a pre-2023-07-01 session raises rather than mispricing it. ADR 0015, Consequences.
EARLIEST_PRICEABLE_DATE = date(2023, 7, 1)


def test_earliest_priceable_date_is_pinned() -> None:
    """Fails loud before the exchange-fee table starts; a backfill must move this assertion."""
    day_before = date.fromordinal(EARLIEST_PRICEABLE_DATE.toordinal() - 1)
    with pytest.raises(CostsError, match="exchange_fee"):
        charges("buy", 100, Decimal("1000"), SEGMENT, day_before)
    priced = charges("buy", 100, Decimal("1000"), SEGMENT, EARLIEST_PRICEABLE_DATE)
    assert priced.total > 0


def _gate_period_starts() -> list[date]:
    """The start of each `must_include_periods` window in config/validation.yaml."""
    config = yaml.safe_load(
        (Path(__file__).parents[1] / "config" / "validation.yaml").read_text(encoding="utf-8")
    )
    periods: list[str] = config["data"]["must_include_periods"]
    return [date.fromisoformat(window.split("/")[0]) for window in periods]


def test_validation_gate_periods_are_not_yet_priceable() -> None:
    """Every `must_include_periods` window in config/validation.yaml predates the table.

    Read from the config rather than hard-coded, so changing the gate windows cannot leave this
    test passing while no longer describing the gate. It documents the gap that blocks P1-03's
    walk-forward; a backfill must invert or narrow it, never delete it while a gap remains
    (ticket P0-16).

    Note the raising component varies by date and is not always the exchange fee: 2008 trips on
    `brokerage` and 2020-03-23 on `stamp_duty`. `exchange_fee` is what binds the *earliest
    priceable date*, not what fails at every gate date.
    """
    starts = _gate_period_starts()
    assert starts, "config/validation.yaml lists no must_include_periods"
    for gate_date in starts:
        assert gate_date < EARLIEST_PRICEABLE_DATE
        with pytest.raises(CostsError, match=r"no .* rate"):
            charges("buy", 100, Decimal("1000"), SEGMENT, gate_date)


def test_unknown_segment_raises() -> None:
    with pytest.raises(CostsError, match="segment"):
        charges("buy", 100, Decimal("1000"), "NSE_FO", date(2026, 11, 10))


def test_unknown_side_raises() -> None:
    with pytest.raises(CostsError, match="side"):
        charges("short", 100, Decimal("1000"), SEGMENT, date(2026, 11, 10))  # type: ignore[arg-type]


def test_zero_quantity_raises() -> None:
    with pytest.raises(CostsError, match="qty"):
        charges("buy", 0, Decimal("1000"), SEGMENT, date(2026, 11, 10))


def test_boolean_qty_raises() -> None:
    """bool is an int in Python: True must not price as qty=1."""
    with pytest.raises(CostsError, match="qty"):
        charges("buy", True, Decimal("1000"), SEGMENT, date(2026, 12, 12))


def test_boolean_sell_isins_raises() -> None:
    with pytest.raises(CostsError, match="sell_isins"):
        settlement_charges(True, date(2026, 12, 12))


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


def test_exactly_twelve_months_over_a_leap_year_is_short_term() -> None:
    """Regression: 2024-01-01 to 2025-01-01 is 366 days but exactly 12 months, so short-term.

    Counting days called this long-term and taxed the gain at 12.5% with the Rs 1.25 lakh
    exemption instead of 20% — an understatement that flattered any hold straddling 29 February.
    """
    trades = [_trade(date(2024, 1, 1), date(2025, 1, 1), 100, "1000", "1200")]
    result = tax(trades)["2024-25"]
    assert result.stcg_gain == Decimal("20000.00")
    assert result.ltcg_gain == Decimal("0.00")
    assert result.stcg_tax == Decimal("4000.00")  # 20%, not 12.5% after exemption


def test_one_day_past_twelve_months_over_a_leap_year_is_long_term() -> None:
    trades = [_trade(date(2024, 1, 1), date(2025, 1, 2), 100, "1000", "1200")]
    result = tax(trades)["2024-25"]
    assert result.ltcg_gain == Decimal("20000.00")
    assert result.stcg_gain == Decimal("0.00")


def test_leap_day_purchase_marks_twelve_months_at_the_end_of_february() -> None:
    """Bought 29 February: the 12-month mark clamps to 28 February, and that day is short-term."""
    on_the_mark = [_trade(date(2024, 2, 29), date(2025, 2, 28), 100, "1000", "1200")]
    assert tax(on_the_mark)["2024-25"].stcg_gain == Decimal("20000.00")
    day_after = [_trade(date(2024, 2, 29), date(2025, 3, 1), 100, "1000", "1200")]
    assert tax(day_after)["2024-25"].ltcg_gain == Decimal("20000.00")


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
