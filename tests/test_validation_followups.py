"""P1-03 review follow-ups: the live 2% limit band, tax judged by year, the exit code of a
qualified pass, and direct tests of the rename, write-off, fraction and momentum-perturbation
paths."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import polars as pl
import pytest

from qp.coverage import Coverage
from qp.features.compute import compute_features
from qp.features.store import FeatureView
from qp.validation import backtest as bt
from qp.validation import gates, tearsheet
from qp.validation.costs import CostsConfig
from qp.validation.validate import _perturbed, variants
from tests.test_validation_harness import make_momentum

ON = "NIFTYBEES"
DAYS = [date(2020, 1, 6), date(2020, 1, 7), date(2020, 1, 8)]
MOMENTUM = "nifty200_momentum"


def _book(
    today: tuple[float, float, float, float], *, before: float = 100.0, factor: float = 1.0
) -> bt._Book:
    """A book over ON: a flat first day, then `today` as open, high, low, close. `factor` is the
    first day's adjustment factor (today's is 1)."""
    flat = (before,) * 4
    rows = [flat, today]
    prices = pl.DataFrame(
        {
            "date": DAYS[:2],
            "symbol": [ON] * 2,
            "series": ["EQ"] * 2,
            **{c: [r[i] for r in rows] for i, c in enumerate(("open", "high", "low", "close"))},
            "adj_close": [before * factor, today[3]],
            "adj_factor": [factor, 1.0],
            "turnover": [1e8] * 2,
        }
    )
    data = bt.market_data(prices, FeatureView(compute_features(prices, DAYS[:2])), DAYS[:2])
    run = bt.BacktestRun("t", Coverage.FULL, "t", Decimal(100_000))
    return bt._Book(run, data, CostsConfig.load())


def _bought(
    book: bt._Book, qty: int = 100, *, price: str = "100", day: date = DAYS[0]
) -> bt._Position:
    position = bt._Position(ON, [bt._Lot(qty, Decimal(price), day)], 1.0, 100.0, day)
    book.held[ON] = position
    return position


# --- the 2% limit band ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bar", "raw"),
    [
        ((101.0, 103.0, 100.0, 102.0), 101.0),  # opens inside the band: the open
        ((90.0, 95.0, 89.0, 94.0), 90.0),  # opens below a buy limit: the better open
        ((103.0, 104.0, 101.0, 102.0), 102.0),  # comes down to the limit: the limit
        ((103.0, 104.0, 102.5, 103.0), None),  # never does: the order expires
    ],
)
def test_a_buy_is_a_limit_order_within_two_percent(
    bar: tuple[float, float, float, float], raw: float | None
) -> None:
    book = _book(bar)
    book.buy(ON, 10, DAYS[1], "rebalance")
    if raw is None:
        assert book.run.fills == [] and book.run.notes["order_expired_limit"] == 1
        assert book.cash == 100_000
    else:
        assert float(book.run.fills[0].price) == pytest.approx(raw * 1.0015, abs=1e-3)


@pytest.mark.parametrize(
    ("bar", "raw"),
    [
        ((99.0, 101.0, 98.0, 100.0), 99.0),
        ((110.0, 111.0, 108.0, 109.0), 110.0),
        ((97.0, 99.0, 96.0, 98.0), 98.0),
        ((97.0, 97.5, 96.0, 97.0), None),
    ],
)
@pytest.mark.parametrize("reason", ["rebalance", "tax"])
def test_a_sell_is_a_limit_order_within_two_percent(
    bar: tuple[float, float, float, float], raw: float | None, reason: str
) -> None:
    book = _book(bar)
    _bought(book)
    book.sell(ON, 100, DAYS[1], bar[0], reason)
    if raw is None:
        assert book.run.fills == [] and book.held[ON].qty == 100
        assert book.run.notes["order_expired_limit"] == 1
    else:
        assert float(book.run.fills[0].price) == pytest.approx(raw * 0.9985, abs=1e-3)


def test_the_band_is_measured_in_the_new_price_basis_after_a_split() -> None:
    book = _book((101.0, 101.0, 101.0, 101.0), before=1000.0, factor=0.1)  # 10:1
    book.buy(ON, 10, DAYS[1], "rebalance")
    assert float(book.run.fills[0].price) == pytest.approx(101 * 1.0015, abs=1e-3)


def test_the_band_after_a_split_is_not_set_from_the_raw_previous_close() -> None:
    """10:1: the previous close of 1000 is 100 today, so a buy opening at 103 is above the limit
    of 102. Against the raw 1000 it would fill at the open."""
    book = _book((103.0, 104.0, 101.0, 102.0), before=1000.0, factor=0.1)
    book.buy(ON, 10, DAYS[1], "rebalance")
    assert float(book.run.fills[0].price) == pytest.approx(102 * 1.0015, abs=1e-3)


def test_a_disaster_stop_is_not_a_limit_order() -> None:
    book = _book((70.0, 71.0, 60.0, 65.0))
    _bought(book).stop = 85.0
    assert book.check_stops(DAYS[1])
    assert float(book.run.fills[0].price) == pytest.approx(70 * 0.9985, abs=1e-3)


# --- fraction and write-off -----------------------------------------------------------------------


def test_a_fraction_left_by_a_bonus_is_paid_in_cash() -> None:
    book = _book((60.0, 61.0, 59.0, 60.0), before=90.0, factor=2 / 3)  # 3 shares become 4.5
    position = _bought(book, 3, price="90")
    position.factor, position.stop = 2 / 3, 75.0
    book.start_day(DAYS[1])
    assert position.qty == 4
    assert book.cash == Decimal(100_000) + Decimal("30.00")  # half a share at the open of 60
    assert float(position.lots[0].price) == pytest.approx(60.0)
    assert position.stop == pytest.approx(50.0)


def _momentum_with(
    change: object, *, table: object = None, delisted: object = None
) -> tuple[bt.MarketData, bt.BacktestRun]:
    base = make_momentum()
    prices = base.prices.drop("key").with_columns(pl.col("symbol").alias("security_key"))
    assert base.universe is not None
    universe = base.universe.with_columns(pl.col("symbol").alias("security_id"))
    moved = change(prices)  # type: ignore[operator]
    data = bt.market_data(
        moved,
        FeatureView(compute_features(moved, base.sessions)),
        base.sessions,
        universe=table(universe) if table else universe,  # type: ignore[operator]
        delisted=delisted,  # type: ignore[arg-type]
        sectors=base.sectors,
    )
    return data, bt.backtest(MOMENTUM, data, coverage=Coverage.FULL, experiment="t")


@pytest.fixture(scope="module")
def unchanged() -> bt.BacktestRun:
    return _momentum_with(lambda p: p)[1]


def _held_on(run: bt.BacktestRun, day: date) -> str:
    held: dict[str, int] = {}
    for fill in run.fills:
        if fill.date < day:
            sign = 1 if fill.side == "buy" else -1
            held[fill.symbol] = held.get(fill.symbol, 0) + sign * fill.qty
    return next(s for s, q in sorted(held.items()) if q > 0 and s.startswith("S"))


CUT = make_momentum().sessions[450]


def test_a_rename_keeps_the_position_and_the_returns(unchanged: bt.BacktestRun) -> None:
    old = _held_on(unchanged, CUT)

    def renamed(column: str) -> pl.Expr:
        hit = (pl.col("symbol") == old) & (pl.col(column) >= CUT)
        return pl.when(hit).then(pl.lit("ZZ")).otherwise(pl.col("symbol")).alias("symbol")

    _, run = _momentum_with(
        lambda p: p.with_columns(renamed("date")),
        table=lambda u: u.with_columns(renamed("asof")),
    )
    assert [v for _, v in run.equity] == pytest.approx([v for _, v in unchanged.equity])
    assert not any(f.symbol == old and f.date >= CUT for f in run.fills)
    assert run.written_off == 0


def test_a_delisted_holding_is_written_off_once_it_is_known(unchanged: bt.BacktestRun) -> None:
    gone = _held_on(unchanged, CUT)
    _, run = _momentum_with(
        lambda p: p.filter(~((pl.col("symbol") == gone) & (pl.col("date") >= CUT))),
        delisted=lambda day: frozenset({gone}) if day >= CUT else frozenset(),
    )
    assert run.written_off > 0 and run.notes["written_off_no_price"] == 1
    assert not any(f.symbol == gone and f.date >= CUT for f in run.fills)


# --- the momentum perturbation --------------------------------------------------------------------


def test_every_momentum_parameter_is_perturbed_and_changes_the_run() -> None:
    changed, unknown = variants(MOMENTUM, 0.2)
    assert not unknown
    labels = [v[0] for v in changed]
    for start in ("lookbacks_months[6]", "lookbacks_months[12]", "skip_recent_months", "top_n"):
        assert sum(label.startswith(start) for label in labels) == 2
    data = bt.loaded(make_momentum(), bt.STRATEGIES[MOMENTUM]())
    base = bt.backtest(MOMENTUM, data, coverage=Coverage.FULL, experiment="t")
    for variant in changed:
        if variant[0].split("=")[0] in ("ma_days", "lookback_months"):
            continue  # the trend gate: perturbed in the trend filter's own test
        moved, strategy = _perturbed(MOMENTUM, data, variant)
        run = bt.backtest(MOMENTUM, moved, strategy=strategy, coverage="full", experiment="t")
        assert run.equity != base.equity, variant[0]
        if variant[2] is not None:
            assert strategy.top_n == variant[2]


# --- tax by year, exit code, what is not modelled -------------------------------------------------


def test_tax_is_complete_only_if_no_year_has_an_untaxed_gain() -> None:
    netted = {"2019-20": Decimal(-500), "2020-21": Decimal(40)}  # a loss overall
    gate = gates.tax_complete(netted, include_tax=True)
    assert gate.status == gates.FAIL and "2020-21" in gate.detail
    assert gates.tax_complete({"2019-20": Decimal(-5)}, include_tax=True).status == gates.PASS
    assert gates.tax_complete({}, include_tax=False).status == gates.FAIL


def test_untaxed_gains_are_kept_by_financial_year() -> None:
    book = _book((100.0, 100.0, 100.0, 100.0))
    lot = bt._Lot(1, Decimal(900), date(2019, 1, 1))
    bar = bt.Bar("LIQUIDBEES", 1000, 1000, 1000, 1000, 1000, 1.0)
    book._close("LIQUIDBEES", bar, lot, 1, Decimal(1000), date(2020, 3, 31))
    book._close("LIQUIDBEES", bar, lot, 1, Decimal(800), date(2020, 4, 1))
    assert book.run.untaxed_by_year == {"2019-20": Decimal(100), "2020-21": Decimal(-100)}
    assert book.run.untaxed_gain == 0


def test_a_qualified_pass_does_not_exit_with_the_usage_error_code() -> None:
    qualified = [gates.Gate("a", gates.PASS_ASSUMED, "")]
    assert gates.exit_code(qualified) == 3


def test_the_tear_sheet_says_which_live_rules_are_not_applied() -> None:
    text = " ".join(tearsheet._LIMITS)
    # the ladder, the volatility target and no averaging down are applied now (P1-12 fixes 2-5)
    for words in ("drawdown ladder", "kill switch", "Surveillance history", "no price today"):
        assert words in text
    assert "limit-price band" not in text
