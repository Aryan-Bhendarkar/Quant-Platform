"""The 2024 rates, the one yearly exemption, loss netting and the 4% cess (P0-23, ADR 0015).

Rates and the cess come from docs/research/p0-23-tax-2024-sources-2026-12-17.md. The order in which
losses and the exemption use up gains is a modelling choice: lowest rate first, which never
understates tax.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.validation.costs import CostsConfig, Trade, tax


def _trade(buy: date, sell: date, gain: str) -> Trade:
    """One share whose gain (or loss) is `gain` rupees."""
    base = Decimal("1000000")
    return Trade(
        symbol="ANY",
        buy_date=buy,
        sell_date=sell,
        qty=1,
        buy_price=base,
        sell_price=base + Decimal(gain),
        instrument="share",
    )


def _long(sell: date, gain: str) -> Trade:
    return _trade(date(2022, 1, 3), sell, gain)


def _short(sell: date, gain: str) -> Trade:
    return _trade(date.fromordinal(sell.toordinal() - 30), sell, gain)


BEFORE = date(2024, 7, 22)
AFTER = date(2024, 7, 23)


# ---------------------------- (a) rates change on 2024-07-23 ---------------------------------


@pytest.mark.parametrize(("sell", "tax_due"), [(BEFORE, "15000.00"), (AFTER, "20000.00")])
def test_short_term_rate_by_sell_date(sell: date, tax_due: str) -> None:
    result = tax([_short(sell, "100000")])["2024-25"]
    assert result.stcg_tax == Decimal(tax_due)


@pytest.mark.parametrize(("sell", "tax_due"), [(BEFORE, "7500.00"), (AFTER, "9375.00")])
def test_long_term_rate_by_sell_date(sell: date, tax_due: str) -> None:
    result = tax([_long(sell, "200000")])["2024-25"]
    assert result.ltcg_taxable_after_exemption == Decimal("75000.00")
    assert result.ltcg_tax == Decimal(tax_due)


# ---------------------------- (b) one limit a year, 10% gains first --------------------------


@pytest.mark.parametrize("reverse", [False, True])
def test_one_exemption_for_gains_on_both_sides_used_on_10_percent_first(reverse: bool) -> None:
    trades = [_long(BEFORE, "80000"), _long(AFTER, "70000")]
    result = tax(trades[::-1] if reverse else trades)["2024-25"]
    # 125,000 covers the whole 10% gain (80,000) and 45,000 of the 12.5% gain.
    assert result.ltcg_taxable_after_exemption == Decimal("25000.00")
    assert result.ltcg_tax == Decimal("3125.00")


# ---------------------------- (c) not per trade ----------------------------------------------


def test_many_small_trades_use_the_exemption_once() -> None:
    result = tax([_long(date(2025, 6, 2), "20000") for _ in range(10)])["2025-26"]
    assert result.ltcg_taxable_after_exemption == Decimal("75000.00")
    assert result.ltcg_tax == Decimal("9375.00")


# ---------------------------- (d) a limit for each year --------------------------------------


def test_each_financial_year_gets_its_own_limit() -> None:
    results = tax([_long(date(2025, 3, 31), "200000"), _long(date(2025, 4, 1), "200000")])
    assert results["2024-25"].ltcg_taxable_after_exemption == Decimal("75000.00")
    assert results["2025-26"].ltcg_taxable_after_exemption == Decimal("75000.00")


# ---------------------------- (e) cess -------------------------------------------------------


@pytest.mark.parametrize(
    ("trades", "fy", "total", "cess"),
    [
        ([_short(BEFORE, "100000")], "2024-25", "15000.00", "600.00"),
        ([_short(AFTER, "100000")], "2024-25", "20000.00", "800.00"),
        ([_long(BEFORE, "200000")], "2024-25", "7500.00", "300.00"),
        ([_long(AFTER, "200000")], "2024-25", "9375.00", "375.00"),
        ([_long(BEFORE, "80000"), _long(AFTER, "70000")], "2024-25", "3125.00", "125.00"),
        ([_long(date(2025, 6, 2), "20000")] * 10, "2025-26", "9375.00", "375.00"),
        ([_long(date(2025, 3, 31), "200000")], "2024-25", "9375.00", "375.00"),
        ([_long(date(2025, 4, 1), "200000")], "2025-26", "9375.00", "375.00"),
        (
            [_short(date(2025, 6, 2), "100000"), _long(date(2025, 6, 2), "200000")],
            "2025-26",
            "29375.00",
            "1175.00",
        ),
    ],
)
def test_cess_is_four_percent_of_the_tax(
    trades: list[Trade], fy: str, total: str, cess: str
) -> None:
    result = tax(trades)[fy]
    assert result.total_tax == Decimal(total)
    assert result.cess == Decimal(cess)
    assert result.total_tax_with_cess == Decimal(total) + Decimal(cess)


def test_cess_is_rounded_to_the_paisa_half_up() -> None:
    # 20% of 15.625 is 3.13 (rounded); 4% of the unrounded 3.125 is 0.125, which rounds up.
    result = tax([_short(date(2025, 6, 2), "15.625")])["2025-26"]
    assert result.cess == Decimal("0.13")


@pytest.mark.parametrize(
    ("sell", "assumed"),
    [
        (date(2023, 3, 31), ("cess",)),  # no source read for the cess before FY 2023-24
        (date(2023, 4, 1), ()),  # read in the enacted Finance Acts
        (date(2026, 3, 31), ()),
        (date(2026, 4, 1), ("cess",)),  # Finance Act 2026 not read
    ],
)
def test_a_cess_with_no_source_is_reported_as_assumed(sell: date, assumed: tuple[str, ...]) -> None:
    result = tax([_trade(date(sell.year - 2, 1, 3), sell, "200000")])
    [only] = result.values()
    assert only.assumed == assumed
    assert only.cess == (only.total_tax * Decimal("0.04")).quantize(Decimal("0.01"), ROUND_HALF_UP)


def test_the_cess_block_is_picked_by_sell_date() -> None:
    cess = CostsConfig.load().cess
    assert [str(block["effective_from"]) for block in cess] == [
        "2005-01-01",
        "2023-04-01",
        "2026-04-01",
    ]


# ---------------------------- (f) losses net before the exemption and the rates --------------


def test_a_long_term_loss_after_july_cancels_a_gain_before_it() -> None:
    result = tax([_long(BEFORE, "200000"), _long(AFTER, "-100000")])["2024-25"]
    assert result.ltcg_gain == Decimal("100000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("0.00")
    assert result.ltcg_tax == Decimal("0.00")


def test_a_long_term_loss_cancels_the_lowest_rate_gain_first() -> None:
    trades = [_long(BEFORE, "200000"), _long(AFTER, "200000"), _long(AFTER, "-100000")]
    result = tax(trades)["2024-25"]
    # 100,000 of the 10% gain is lost, 100,000 exempted; 25,000 more exemption comes off 12.5%.
    assert result.ltcg_taxable_after_exemption == Decimal("175000.00")
    assert result.ltcg_tax == Decimal("21875.00")


def test_a_short_term_loss_after_july_cancels_a_gain_before_it() -> None:
    result = tax([_short(BEFORE, "100000"), _short(AFTER, "-60000")])["2024-25"]
    assert result.stcg_gain == Decimal("40000.00")
    assert result.stcg_tax == Decimal("6000.00")  # the 40,000 left was taxed at 15%


def test_a_short_term_loss_is_not_set_off_against_a_long_term_gain() -> None:
    """Chosen to overstate tax until section 70 is read from an official text (ADR 0015)."""
    result = tax([_short(date(2025, 6, 2), "-100000"), _long(date(2025, 6, 2), "300000")])
    assert result["2025-26"].ltcg_tax == Decimal("21875.00")
    assert result["2025-26"].stcg_tax == Decimal("0.00")


def test_a_long_term_loss_is_not_set_off_against_a_short_term_gain() -> None:
    result = tax([_long(date(2025, 6, 2), "-100000"), _short(date(2025, 6, 2), "100000")])
    assert result["2025-26"].stcg_tax == Decimal("20000.00")


def test_an_exempt_long_term_loss_cancels_nothing() -> None:
    """Before 2018-04-01 long-term gains were exempt, so their losses are not in the computation."""
    result = tax(
        [
            _trade(date(2015, 1, 5), date(2017, 6, 1), "-100000"),
            _short(date(2017, 6, 1), "100000"),
        ]
    )["2017-18"]
    assert result.ltcg_gain == Decimal("-100000.00")
    assert result.stcg_tax == Decimal("15000.00")


# ---------------------------- (g) properties -------------------------------------------------

_amounts = st.integers(min_value=-500_000, max_value=500_000)
_sells = st.sampled_from([date(2024, 4, 1), BEFORE, AFTER, date(2025, 3, 31)])
_rows = st.lists(st.tuples(_sells, _amounts), max_size=8)
_losses = st.tuples(_sells, st.integers(min_value=-500_000, max_value=-1))


@settings(max_examples=200, deadline=None)
@given(_rows, _losses)
def test_long_term_tax_is_bounded_and_a_loss_never_raises_it(
    rows: list[tuple[date, int]], loss: tuple[date, int]
) -> None:
    trades = [_long(sell, str(gain)) for sell, gain in rows]
    worse = [*trades, _long(loss[0], str(loss[1]))]
    before = tax(trades).get("2024-25")
    after = tax(worse)["2024-25"]
    before_tax = before.ltcg_tax if before else Decimal("0")
    gain = before.ltcg_gain if before else Decimal("0")
    assert before_tax <= max(Decimal("0"), gain) * Decimal("0.125")
    assert after.ltcg_tax <= before_tax


@settings(max_examples=200, deadline=None)
@given(_rows, _losses)
def test_a_short_term_loss_never_raises_tax(
    rows: list[tuple[date, int]], loss: tuple[date, int]
) -> None:
    trades = [_short(sell, str(gain)) for sell, gain in rows]
    worse = [*trades, _short(loss[0], str(loss[1]))]
    before = tax(trades).get("2024-25")
    after = tax(worse)["2024-25"]
    assert after.total_tax_with_cess <= (before.total_tax_with_cess if before else Decimal("0"))
