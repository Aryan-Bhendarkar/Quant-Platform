"""Capital-gains tax before 2008 and 2018, and the 2018 grandfathering rule (P0-21, ADR 0015).

Rates come from the saved sources in docs/research/p0-21-tax-sources-2026-12-17.md. Every test
sits on a date the law changes on, one side or the other.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from qp.validation.costs import VERIFICATION_LEVELS, CostsConfig, CostsError, Trade, tax


def _trade(
    buy: date,
    sell: date,
    buy_price: str,
    sell_price: str,
    *,
    close: str | None = None,
    qty: int = 10_000,
    symbol: str = "ANY",
    instrument: str = "share",
) -> Trade:
    return Trade(
        symbol=symbol,
        buy_date=buy,
        sell_date=sell,
        qty=qty,
        buy_price=Decimal(buy_price),
        sell_price=Decimal(sell_price),
        instrument=instrument,  # type: ignore[arg-type]
        close_2018_01_31=None if close is None else Decimal(close),
    )


# ---------------------------- short-term: 10% to 2008-03-31, 15% from 2008-04-01 --------------


def test_the_first_day_of_price_history_prices() -> None:
    result = tax([_trade(date(2004, 12, 1), date(2005, 1, 3), "100", "110")])["2004-05"]
    assert result.stcg_gain == Decimal("100000.00")
    assert result.stcg_tax == Decimal("10000.00")  # 10%


def test_stcg_is_ten_percent_on_the_last_day_before_the_2008_change() -> None:
    result = tax([_trade(date(2008, 1, 2), date(2008, 3, 31), "100", "110")])["2007-08"]
    assert result.stcg_tax == Decimal("10000.00")


def test_stcg_is_fifteen_percent_on_the_day_of_the_2008_change() -> None:
    result = tax([_trade(date(2008, 1, 2), date(2008, 4, 1), "100", "110")])["2008-09"]
    assert result.stcg_tax == Decimal("15000.00")


# ---------------------------- long-term: exempt to 2018-03-31, 10% over Rs 1 lakh after ------


def test_ltcg_is_exempt_on_the_last_day_before_2018_04_01() -> None:
    result = tax([_trade(date(2015, 1, 1), date(2018, 3, 31), "100", "110")])["2017-18"]
    assert result.ltcg_gain == Decimal("100000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("0.00")
    assert result.ltcg_tax == Decimal("0.00")


def test_ltcg_is_taxed_with_a_one_lakh_exemption_on_2018_04_01() -> None:
    # A close equal to the cost makes the grandfathering rule neutral, so only the rate shows.
    trade = _trade(date(2015, 1, 1), date(2018, 4, 1), "100", "130", close="100")
    result = tax([trade])["2018-19"]
    assert result.ltcg_gain == Decimal("300000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("200000.00")
    assert result.ltcg_tax == Decimal("20000.00")


def test_an_exempt_year_does_not_use_up_a_later_years_exemption() -> None:
    results = tax(
        [
            _trade(date(2015, 1, 1), date(2018, 3, 30), "100", "130"),
            _trade(date(2015, 1, 1), date(2018, 4, 2), "100", "130", close="100"),
        ]
    )
    assert results["2017-18"].ltcg_tax == Decimal("0.00")
    assert results["2018-19"].ltcg_taxable_after_exemption == Decimal("200000.00")


# ---------------------------- grandfathering: cost = max(actual, min(close, sale)) ------------

SOLD = date(2018, 6, 1)
BOUGHT = date(2016, 1, 1)


@pytest.mark.parametrize(
    ("buy_price", "close", "sell_price", "expected_gain"),
    [
        ("100", "150", "200", "500000.00"),  # close between: the close is the cost
        ("100", "80", "200", "1000000.00"),  # close under the actual cost: actual cost
        ("100", "250", "200", "0.00"),  # close over the sale price: capped at the sale price
        ("100", "200", "200", "0.00"),  # close equal to the sale price
        ("100", "100", "200", "1000000.00"),  # close equal to the actual cost
        ("300", "250", "200", "-1000000.00"),  # a real loss stays a loss
        ("300", "350", "200", "-1000000.00"),  # a high close cannot turn a loss into a gain
    ],
)
def test_the_cost_is_the_higher_of_actual_and_the_capped_close(
    buy_price: str, close: str, sell_price: str, expected_gain: str
) -> None:
    result = tax([_trade(BOUGHT, SOLD, buy_price, sell_price, close=close)])["2018-19"]
    assert result.ltcg_gain == Decimal(expected_gain)


def test_grandfathering_feeds_the_exemption_and_the_rate() -> None:
    result = tax([_trade(BOUGHT, SOLD, "100", "200", close="150")])["2018-19"]
    assert result.ltcg_gain == Decimal("500000.00")
    assert result.ltcg_taxable_after_exemption == Decimal("400000.00")
    assert result.ltcg_tax == Decimal("40000.00")  # 10% of 4 lakh, not of 9 lakh


def test_bought_on_2018_01_31_is_grandfathered() -> None:
    trade = _trade(date(2018, 1, 31), date(2019, 4, 1), "100", "200", close="150")
    assert tax([trade])["2019-20"].ltcg_gain == Decimal("500000.00")


def test_bought_on_2018_02_01_is_not_grandfathered() -> None:
    trade = _trade(date(2018, 2, 1), date(2019, 4, 1), "100", "200", close="150")
    assert tax([trade])["2019-20"].ltcg_gain == Decimal("1000000.00")


def test_bought_on_2018_02_01_needs_no_close() -> None:
    trade = _trade(date(2018, 2, 1), date(2019, 4, 1), "100", "200")
    assert tax([trade])["2019-20"].ltcg_gain == Decimal("1000000.00")


def test_sold_on_2018_03_31_is_exempt_whatever_the_close() -> None:
    with_close = tax([_trade(BOUGHT, date(2018, 3, 31), "100", "200", close="150")])["2017-18"]
    without = tax([_trade(BOUGHT, date(2018, 3, 31), "100", "200")])["2017-18"]
    assert with_close.ltcg_gain == without.ltcg_gain == Decimal("1000000.00")  # actual cost
    assert with_close.ltcg_tax == without.ltcg_tax == Decimal("0.00")


def test_sold_on_2018_04_01_needs_the_close() -> None:
    with pytest.raises(CostsError, match="2018-01-31"):
        tax([_trade(BOUGHT, date(2018, 4, 1), "100", "200")])


@pytest.mark.parametrize("close", ["0", "-5"])
def test_a_close_that_is_not_positive_raises(close: str) -> None:
    with pytest.raises(CostsError, match="close"):
        tax([_trade(BOUGHT, SOLD, "100", "200", close=close)])


def test_a_short_term_sale_after_2018_04_01_is_not_grandfathered() -> None:
    """Section 55(2)(ac) is for long-term gains: 2.5 months is short-term, on actual cost."""
    trade = _trade(date(2018, 1, 15), date(2018, 4, 2), "100", "200", close="150")
    result = tax([trade])["2018-19"]
    assert result.stcg_gain == Decimal("1000000.00")
    assert result.stcg_tax == Decimal("150000.00")  # 15%


def test_a_short_term_sale_after_2018_04_01_needs_no_close() -> None:
    tax([_trade(date(2018, 1, 15), date(2018, 4, 2), "100", "200")])


def test_the_twelve_month_mark_still_decides_which_rule_applies() -> None:
    # Bought 2018-01-31, sold exactly 12 months on: short-term, so no grandfathering.
    on_the_mark = _trade(date(2018, 1, 31), date(2019, 1, 31), "100", "200", close="150")
    day_after = _trade(date(2018, 1, 31), date(2019, 2, 1), "100", "200", close="150")
    assert tax([on_the_mark])["2018-19"].stcg_gain == Decimal("1000000.00")
    assert tax([day_after])["2018-19"].ltcg_gain == Decimal("500000.00")


def test_an_equity_fund_unit_is_grandfathered_too() -> None:
    trade = _trade(
        BOUGHT, SOLD, "100", "200", close="150", symbol="NIFTYBEES", instrument="equity_fund_unit"
    )
    assert tax([trade])["2018-19"].ltcg_gain == Decimal("500000.00")


# ---------------------------- the config -------------------------------------------------------


def test_every_tax_block_before_2024_states_how_it_is_verified() -> None:
    config = CostsConfig.load()
    for block in [*config.stcg, *config.ltcg]:
        if block["effective_from"] < date(2024, 7, 23):
            assert block["verification"] in VERIFICATION_LEVELS, block


def test_the_tax_history_starts_before_the_price_history() -> None:
    config = CostsConfig.load()
    assert min(block["effective_from"] for block in config.stcg) <= date(2005, 1, 3)
    assert min(block["effective_from"] for block in config.ltcg) <= date(2005, 1, 3)
