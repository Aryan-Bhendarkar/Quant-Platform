"""P1-03: walk-forward harness, gates, tear sheet and the survivor-only refusal."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.coverage import Coverage, SurvivorOnlyError
from qp.data.corporate_actions import ex_dates
from qp.decision.plan import BuildPlan
from qp.decision.sleeve import reached, switch_target
from qp.features.compute import compute_features
from qp.features.store import FeatureView
from qp.strategies.base import SIGNAL_SCHEMA
from qp.validation import backtest as bt
from qp.validation import gates, ledger, tearsheet, trials
from qp.validation import validate as validation
from qp.validation.benchmark import BenchmarkError, load_tri
from qp.validation.costs import CostsConfig, charges, tax
from qp.validation.validate import validate

ON, OFF = "NIFTYBEES", "LIQUIDBEES"


def _sessions(first: date, count: int) -> list[date]:
    days: list[date] = []
    day = first
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _closes(count: int, seed: int = 7) -> np.ndarray:
    """A deterministic path with a long rise, a slow fall and a recovery, so the trend switches."""
    rng = np.random.default_rng(seed)
    drift = np.full(count, 0.0008)
    drift[count // 3 : count // 2] = -0.003
    return 100.0 * np.exp(np.cumsum(drift + rng.normal(0, 0.006, count)))


def _bars(symbol: str, days: list[date], close: np.ndarray) -> pl.DataFrame:
    opening = np.concatenate([[close[0]], close[:-1]]) * 1.001
    return pl.DataFrame(
        {
            "date": days,
            "symbol": [symbol] * len(days),
            "series": ["EQ"] * len(days),
            "open": opening,
            "high": np.maximum(opening, close) * 1.004,
            "low": np.minimum(opening, close) * 0.996,
            "close": close,
            "adj_close": close,
            "adj_factor": [1.0] * len(days),
            "turnover": [1e8] * len(days),
        }
    )


def trial_log(folder: Path) -> trials.TrialLog:
    ledger.create(folder / "trial_ledger.csv")
    return trials.TrialLog(folder / "trial_ledger.csv", folder / "mlruns", author="test")


def make_data(first: date = date(2006, 1, 2), count: int = 900, seed: int = 1) -> bt.MarketData:
    days = _sessions(first, count)
    prices = pl.concat(
        [_bars(ON, days, _closes(count, seed)), _bars(OFF, days, np.full(count, 1000.0))]
    )
    return bt.market_data(prices, FeatureView(compute_features(prices, days)), days)


def tri(data: bt.MarketData, growth: float = 0.0003) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": data.sessions,
            "value": [1000.0 * (1 + growth) ** i for i in range(len(data.sessions))],
        }
    )


@pytest.fixture(scope="module")
def data() -> bt.MarketData:
    return make_data()


@pytest.fixture(scope="module")
def run(data: bt.MarketData) -> bt.BacktestRun:
    return bt.backtest("index_trend_filter", data, coverage=Coverage.FULL, experiment="t")


# --- the coverage stamp ---------------------------------------------------------------------------


@pytest.mark.parametrize("stamp", [Coverage.SURVIVOR_ONLY, "survivor_only", "", "partial", None])
def test_a_survivor_only_or_unknown_stamp_is_refused_before_anything_runs(
    stamp: object, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData, tmp_path: Path
) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise AssertionError("a return was computed")

    monkeypatch.setattr(bt, "_simulate", explode)
    with pytest.raises(SurvivorOnlyError, match="validate index_trend_filter"):
        bt.backtest(
            "index_trend_filter",
            data,
            coverage=stamp,  # type: ignore[arg-type]
            experiment="validate index_trend_filter",
        )
    with pytest.raises(SurvivorOnlyError, match="validate index_trend_filter"):
        validate(
            "index_trend_filter",
            data,
            coverage=stamp,  # type: ignore[arg-type]
            benchmark=None,
            log=trial_log(tmp_path),
        )


def test_the_stamp_has_no_default(data: bt.MarketData) -> None:
    with pytest.raises(TypeError):
        bt.backtest("index_trend_filter", data, experiment="t")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        validate("index_trend_filter", data, benchmark=None)  # type: ignore[call-arg]


@pytest.mark.leakage
def test_the_stamp_does_not_change_a_return(data: bt.MarketData, run: bt.BacktestRun) -> None:
    again = bt.backtest("index_trend_filter", data, coverage="full", experiment="t")
    assert again.equity == run.equity


# --- costs and tax --------------------------------------------------------------------------------


def test_every_fill_carries_statutory_charges(run: bt.BacktestRun) -> None:
    assert len(run.fills) > 4
    assert {f.side for f in run.fills} == {"buy", "sell"}
    for fill in run.fills:
        assert fill.charges.total > 0
        kind = "equity_fund_unit" if fill.symbol == ON else "other_fund_unit"
        expected = charges(
            fill.side,  # type: ignore[arg-type]
            fill.qty,
            fill.price,
            "NSE_EQ_DELIVERY",
            fill.date,
            instrument=kind,
            symbol=fill.symbol,
        )
        assert fill.charges == expected


def test_the_cost_total_exceeds_the_statutory_charges_by_the_slippage_term(
    run: bt.BacktestRun,
) -> None:
    summary = tearsheet.cost_summary(run)
    statutory = sum(f.charges.total for f in run.fills) + sum(s.total for _, s in run.settlements)
    slippage = sum(f.slippage for f in run.fills)
    assert slippage > 0
    assert Decimal(summary["total"]) - statutory >= slippage
    assert Decimal(summary["total"]) - statutory == slippage + sum(f.top_up for f in run.fills)
    for fill in run.fills:
        # slippage_per_side 0.0015 of the value at the unslipped price
        unslipped = fill.turnover / (1 + Decimal("0.0015") * (1 if fill.side == "buy" else -1))
        assert float(fill.slippage) == pytest.approx(float(unslipped) * 0.0015, rel=1e-3, abs=0.01)
        # and never under conservative_total_per_side
        floor = fill.turnover * Decimal("0.003")
        assert fill.charges.total + fill.slippage + fill.top_up >= floor - Decimal("0.01")


def test_after_tax_uses_tax_with_cess(run: bt.BacktestRun) -> None:
    assert run.taxes
    assert run.tax_paid == sum(t.total_tax_with_cess for t in run.taxes.values())
    again = tax(run.trades)
    assert sum(t.total_tax_with_cess for t in again.values()) == run.tax_paid
    assert any(t.cess > 0 for t in run.taxes.values())


def test_untaxed_fund_units_are_reported_not_hidden(run: bt.BacktestRun) -> None:
    assert all(t.symbol != OFF for t in run.trades)
    assert any(f.symbol == OFF and f.side == "sell" for f in run.fills)
    # flat price: only slippage, so a loss
    assert run.untaxed_gain < 0


def test_cash_never_goes_negative(run: bt.BacktestRun) -> None:
    assert run.min_cash >= -1


# --- the fills follow the live rules --------------------------------------------------------------


def test_fills_are_the_next_open_after_the_decision(
    data: bt.MarketData, run: bt.BacktestRun
) -> None:
    opens = {(k, d): b.open for k, bars in data.bars.items() for d, b in bars.items()}
    for fill in run.fills:
        if fill.reason in ("stop", "final"):
            continue
        slip = 1.0015 if fill.side == "buy" else 0.9985
        assert float(fill.price) == pytest.approx(opens[fill.symbol, fill.date] * slip, rel=1e-5)


def test_a_crash_fires_the_disaster_stop() -> None:
    count = 700
    days = _sessions(date(2006, 1, 2), count)
    close = 100.0 * np.exp(np.cumsum(np.full(count, 0.001)))
    close[500:] *= 0.65
    prices = pl.concat([_bars(ON, days, close), _bars(OFF, days, np.full(count, 1000.0))])
    crashed = bt.market_data(prices, FeatureView(compute_features(prices, days)), days)
    result = bt.backtest("index_trend_filter", crashed, coverage=Coverage.FULL, experiment="t")
    stops = [f for f in result.fills if f.reason == "stop"]
    assert stops and stops[0].date == days[500]
    assert stops[0].side == "sell"


def test_a_split_changes_the_quantity_not_the_value(
    data: bt.MarketData, run: bt.BacktestRun
) -> None:
    """The same company quoted ten times higher before a 10:1 split."""
    cut = data.sessions[600]
    factor = pl.when((pl.col("symbol") == ON) & (pl.col("date") < cut)).then(0.1).otherwise(1.0)
    raw = data.prices.drop("key").with_columns(
        *((pl.col(c) / factor).alias(c) for c in ("open", "high", "low", "close")),
        factor.alias("adj_factor"),
    )
    split = bt.market_data(raw, data.features, data.sessions)
    result = bt.backtest("index_trend_filter", split, coverage=Coverage.FULL, experiment="t")
    assert [v for _, v in result.equity] == pytest.approx([v for _, v in run.equity], rel=0.01)


@pytest.mark.parametrize("chosen", [ON, OFF])
def test_switch_target_respects_the_turnover_limit(chosen: str) -> None:
    held = {OFF if chosen == ON else ON: 1.0}
    seen = dict(held)
    for _ in range(12):
        target = switch_target(seen, chosen, max_turnover=0.25)
        moved = sum(abs(target.get(s, 0) - seen.get(s, 0)) for s in {*target, *seen})
        assert moved <= 0.25 + 1e-9
        seen = target
    assert seen == {chosen: 1.0}


@settings(deadline=None)
@given(
    st.floats(0, 1),
    st.floats(0, 1),
    st.floats(0.01, 2),
    st.sampled_from([ON, OFF]),
)
def test_switch_target_never_levers_or_shorts(
    on: float, off: float, limit: float, chosen: str
) -> None:
    total = max(on + off, 1.0)
    held = {ON: on / total, OFF: off / total}
    target = switch_target(held, chosen, max_turnover=limit)
    assert all(w >= 0 for w in target.values())
    assert sum(target.values()) <= 1 + 1e-9


# --- leakage --------------------------------------------------------------------------------------


@pytest.mark.leakage
def test_a_price_on_or_after_the_holdout_is_refused() -> None:
    days = _sessions(date(2024, 11, 1), 60)
    prices = _bars(ON, days, _closes(60))
    with pytest.raises(bt.HoldoutLeakError):
        bt.market_data(prices, FeatureView(compute_features(prices, days)), days)
    early = prices.filter(pl.col("date") < date(2025, 1, 1))
    early_days = [d for d in days if d < date(2025, 1, 1)]
    with pytest.raises(bt.HoldoutLeakError):
        bt.market_data(early, FeatureView(compute_features(prices, days)), early_days)
    with pytest.raises(bt.HoldoutLeakError):
        bt.market_data(early, FeatureView(compute_features(early)), days)


@pytest.mark.leakage
def test_changing_the_future_does_not_change_past_returns(
    data: bt.MarketData, run: bt.BacktestRun
) -> None:
    cut = data.sessions[650]
    moved = data.prices.with_columns(
        *(
            pl.when(pl.col("date") > cut).then(pl.col(c) * 1.5).otherwise(pl.col(c)).alias(c)
            for c in ("open", "high", "low", "close", "adj_close")
        )
    )
    # a later split also rescales every earlier adjusted level
    moved = moved.with_columns(
        (pl.col("adj_close") * 0.2).alias("adj_close"),
        (pl.col("adj_factor") * 0.2).alias("adj_factor"),
    )
    other = bt.market_data(
        moved, FeatureView(compute_features(moved, data.sessions)), data.sessions
    )
    changed = bt.backtest("index_trend_filter", other, coverage=Coverage.FULL, experiment="t")
    past = [(d, v) for d, v in run.equity if d <= cut]
    again = [(d, v) for d, v in changed.equity if d <= cut]
    assert [d for d, _ in again] == [d for d, _ in past]
    assert [v for _, v in again] == pytest.approx([v for _, v in past], rel=1e-9)
    assert changed.equity[-1][1] != run.equity[-1][1]


# --- the momentum path ----------------------------------------------------------------------------


class Labels:
    """A sector lookup: `S00`..`S31` in eight sectors, `missing` names unlabelled."""

    def __init__(self, missing: int = 0) -> None:
        self.missing = {f"S{i:02d}" for i in range(missing)}
        self.asked: list[tuple[str, date]] = []

    def of(self, symbol: str, day: date, *, security_id: str | None = None) -> str | None:
        self.asked.append((symbol, day))
        if symbol in self.missing or not symbol.startswith("S"):
            return None
        return f"sector{int(symbol[1:]) % 8}"


def make_momentum(count: int = 700, sectors: Labels | None = None) -> bt.MarketData:
    days = _sessions(date(2006, 1, 2), count)
    rng = np.random.default_rng(3)
    frames = [
        _bars(ON, days, 100 * np.exp(np.cumsum(np.full(count, 0.0008)))),
        _bars(OFF, days, np.full(count, 1000.0)),
    ]
    names = [f"S{i:02d}" for i in range(32)]
    for name in names:
        step = rng.normal(0.0006, 0.012, count)
        frames.append(_bars(name, days, 200 * np.exp(np.cumsum(step))))
    prices = pl.concat(frames)
    month_ends = sorted(
        {max(d for d in days if (d.year, d.month) == (x.year, x.month)) for x in days}
    )
    universe = pl.DataFrame(
        [
            {"asof": m, "as_of": m + timedelta(days=1), "symbol": n, "coverage": "full"}
            for m in month_ends
            for n in names
        ]
    )
    return bt.market_data(
        prices,
        FeatureView(compute_features(prices, days)),
        days,
        universe=universe,
        sectors=sectors or Labels(),
    )


def test_the_momentum_sleeve_runs_through_construct() -> None:
    result = bt.backtest(
        "nifty200_momentum", make_momentum(), coverage=Coverage.FULL, experiment="t"
    )
    held = {f.symbol for f in result.fills if f.side == "buy"}
    assert len(held - {ON, OFF}) >= 15
    assert all(f.charges.total > 0 for f in result.fills)


def test_the_momentum_backtest_passes_dated_sector_labels_to_construct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = bt.construct
    given: list[tuple[date, dict[str, str | None]]] = []
    labels = Labels()

    def spy(asof: Any, *args: Any, **kwargs: Any) -> Any:
        given.append((kwargs["last_session"], dict(args[3])))
        # the labels of this decision were looked up for its own day, never a later one
        if args[3]:  # no names yet, so nothing was looked up
            assert {day for _, day in labels.asked[-len(args[3]) :]} == {kwargs["last_session"]}
        return real(asof, *args, **kwargs)

    monkeypatch.setattr(bt, "construct", spy)
    real_budget: list[float] = []

    def budget_spy(asof: Any, *args: Any, **kwargs: Any) -> Any:
        real_budget.append(kwargs["budget"])
        return spy(asof, *args, **kwargs)

    monkeypatch.setattr(bt, "construct", budget_spy)
    bt.backtest(
        "nifty200_momentum", make_momentum(sectors=labels), coverage=Coverage.FULL, experiment="t"
    )
    assert set(real_budget) == {0.6}  # fix 6
    assert given
    assert all(sectors[s] is not None for _, sectors in given for s in sectors if s.startswith("S"))


def test_a_momentum_backtest_without_sector_labels_is_refused() -> None:
    data = dataclasses.replace(make_momentum(300), sectors=None)
    with pytest.raises(bt.BacktestError, match="sector"):
        bt.backtest("nifty200_momentum", data, coverage=Coverage.FULL, experiment="t")


def test_switch_target_sells_down_to_a_smaller_budget_within_the_turnover_limit() -> None:
    assert switch_target({ON: 0.40}, ON, max_turnover=0.25, budget=0.30) == {
        ON: pytest.approx(0.30)
    }
    assert switch_target({ON: 0.60}, ON, max_turnover=0.25, budget=0.20) == {
        ON: pytest.approx(0.35)
    }
    assert not reached({ON: 0.35}, ON, budget=0.20)
    assert reached({ON: 0.20}, ON, budget=0.20)


def test_the_drawdown_gate_is_scaled_by_the_capital_share(report: tearsheet.Report) -> None:
    # fix 6: the trend sleeve has 40%, so 35% becomes 14%
    (gate,) = [g for g in report.gates if g.name == "max_drawdown"]
    assert "at most 14%" in gate.detail


def test_the_sleeve_is_held_at_its_capital_share(
    data: bt.MarketData, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bt.switch_target
    budgets: list[tuple[str, float]] = []

    def spy(current: Any, chosen: str, **kwargs: Any) -> dict[str, float]:
        budgets.append((chosen, kwargs["budget"]))
        return real(current, chosen, **kwargs)

    monkeypatch.setattr(bt, "switch_target", spy)
    bt.backtest("index_trend_filter", data, coverage=Coverage.FULL, experiment="t")
    assert {round(b, 6) for s, b in budgets if s == OFF} == {0.4}
    assert all(0 < b <= 0.4 + 1e-12 for s, b in budgets if s == ON)


def test_the_index_etf_is_sized_to_the_volatility_target(monkeypatch: pytest.MonkeyPatch) -> None:
    # about 60% a year: 15% / 60% = a quarter of the book, under the 40% share
    days = _sessions(date(2006, 1, 2), 900)
    rng = np.random.default_rng(5)
    close = 100 * np.exp(np.cumsum(rng.normal(0.003, 0.038, len(days))))
    prices = pl.concat([_bars(ON, days, close), _bars(OFF, days, np.full(len(days), 1000.0))])
    wild = bt.market_data(prices, FeatureView(compute_features(prices, days)), days)
    real, budgets = bt.switch_target, []

    def spy(current: Any, chosen: str, **kwargs: Any) -> Any:
        if chosen == ON:
            budgets.append(kwargs["budget"])
        return real(current, chosen, **kwargs)

    monkeypatch.setattr(bt, "switch_target", spy)
    bt.backtest("index_trend_filter", wild, coverage=Coverage.FULL, experiment="t")
    assert budgets and max(budgets) < 0.33  # the share alone would be 0.40


@pytest.mark.parametrize(("missing", "refused"), [(1, False), (2, True)])
def test_a_month_under_95_percent_labelled_is_refused(missing: int, refused: bool) -> None:
    # 31 of 32 is 96.9%, 30 of 32 is 93.8%
    data = make_momentum(sectors=Labels(missing))
    if refused:
        with pytest.raises(bt.BacktestError, match="95%"):
            bt.backtest("nifty200_momentum", data, coverage=Coverage.FULL, experiment="t")
    else:
        bt.backtest("nifty200_momentum", data, coverage=Coverage.FULL, experiment="t")


def test_the_label_check_reads_neither_earlier_months_nor_the_holdout() -> None:
    data = make_momentum(sectors=Labels())
    assert data.universe is not None
    unlabelled = data.universe.head(1).with_columns(
        pl.lit("ZZZ").alias("symbol"), pl.lit(date(2026, 1, 30)).alias("asof")
    )
    table = pl.concat([data.universe, unlabelled])  # a holdout month, not one label
    bt._check_labels(dataclasses.replace(data, universe=table), "t")


def test_a_survivor_only_universe_table_is_refused() -> None:
    data = make_momentum(300)
    assert data.universe is not None
    stamped = data.universe.with_columns(pl.lit("survivor_only").alias("coverage"))
    bad = bt.market_data(data.prices, data.features, data.sessions, universe=stamped)
    with pytest.raises(SurvivorOnlyError):
        bt.backtest("nifty200_momentum", bad, coverage=Coverage.FULL, experiment="t")


# --- the benchmark --------------------------------------------------------------------------------


def _tri_file(folder: Path, name: str, rows: list[tuple[str, str]], header: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f'"IndexName","Date","{header}"'] + [f'"NIFTY 50","{d}","{v}"' for d, v in rows]
    (folder / name).write_text("\n".join(lines), encoding="utf-8")


@pytest.mark.leakage
def test_the_benchmark_loader_reads_total_return_only_and_never_the_holdout(tmp_path: Path) -> None:
    root = tmp_path / "raw" / "index_history" / "NIFTY_50"
    with pytest.raises(BenchmarkError, match="not held"):
        load_tri(tmp_path)
    _tri_file(root / "PR", "x_PR_01012005to31122005.csv", [("03 Jan 2005", "1")], "Close")
    with pytest.raises(BenchmarkError, match="not held"):
        load_tri(tmp_path)
    header = "Total Returns Index"
    _tri_file(
        root / "TR",
        "N_Historical_TR_01012024to31122024.csv",
        [("31 Dec 2024", "31"), ("30 Dec 2024", "30")],
        header,
    )
    # unreadable on purpose: a holdout file must not even be opened
    (root / "TR" / "N_Historical_TR_01012025to31122025.csv").write_bytes(b"\xff\xfe\x00")
    frame = load_tri(tmp_path)
    assert frame["date"].to_list() == [date(2024, 12, 30), date(2024, 12, 31)]
    assert frame["value"].to_list() == [30.0, 31.0]
    _tri_file(
        root / "TR", "N_Historical_TR_01012023to31122023.csv", [("02 Jan 2023", "1")], "Close"
    )
    with pytest.raises(BenchmarkError, match="Total Returns Index"):
        load_tri(tmp_path)


# --- gates and tear sheet -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def report(data: bt.MarketData, tmp_path_factory: pytest.TempPathFactory) -> tearsheet.Report:
    log = trial_log(tmp_path_factory.mktemp("trials"))
    return validate(
        "index_trend_filter", data, coverage=Coverage.FULL, benchmark=tri(data), log=log
    )


RULES = {
    "data_coverage",
    "min_history_years",
    "must_include_periods",
    "walk_forward_sharpe",
    "deflated_sharpe",
    "perturbed_sharpe",
    "max_drawdown",
    "benchmark",
    "tax_complete",
}


def test_every_gate_rule_is_shown_pass_or_fail(report: tearsheet.Report) -> None:
    assert {g.name for g in report.gates} == RULES
    assert all(g.status in (gates.PASS, gates.PASS_ASSUMED, gates.FAIL) for g in report.gates)
    by_name = {g.name: g for g in report.gates}
    assert "11 trials" in by_name["deflated_sharpe"].detail
    assert by_name["min_history_years"].status == gates.FAIL
    assert report.exit_code == 1


def test_the_perturbation_runs_each_parameter_down_and_up(report: tearsheet.Report) -> None:
    labels = {v["label"] for v in report.data["perturbation"]}
    assert labels == {
        "ma_days=160",
        "ma_days=240",
        "lookback_months=9.6",
        "lookback_months=14.4",
    }
    sharpes = [v["sharpe"] for v in report.data["perturbation"]]
    assert len(set(sharpes)) > 1


def test_a_missing_benchmark_fails_the_gate(data: bt.MarketData, tmp_path: Path) -> None:
    result = validate(
        "index_trend_filter",
        data,
        coverage=Coverage.FULL,
        benchmark=None,
        log=trial_log(tmp_path),
    )
    gate = next(g for g in result.gates if g.name == "benchmark")
    assert gate.status == gates.FAIL and "not held" in gate.detail


def test_the_brokerage_rerun_is_shown_beside_the_base(report: tearsheet.Report) -> None:
    passed = [g for g in report.gates if g.status != gates.FAIL and g.rate_dependent]
    assert passed  # a passing gate on 2006-2009 data
    assert report.data["brokerage_stress"]["brokerage_percent_per_side"] == 0.5
    assert all(g.stressed is not None for g in report.gates if g.rate_dependent)


def test_a_pass_priced_mostly_from_assumed_rates_is_not_plain() -> None:
    assert gates.qualify(gates.PASS, assumed_share=0.51) == gates.PASS_ASSUMED
    assert gates.qualify(gates.PASS, assumed_share=0.5) == gates.PASS
    assert gates.qualify(gates.FAIL, assumed_share=0.9) == gates.FAIL


@pytest.mark.parametrize(
    ("statuses", "code"),
    [
        ([gates.PASS, gates.PASS], 0),
        ([gates.PASS, gates.PASS_ASSUMED], 3),
        ([gates.PASS_ASSUMED, gates.FAIL], 1),
        ([], 1),
    ],
)
def test_exit_code_is_zero_only_if_every_gate_passes(statuses: list[str], code: int) -> None:
    assert gates.exit_code([gates.Gate(str(i), s, "") for i, s in enumerate(statuses)]) == code


def test_the_tear_sheet_is_written_as_json_and_html(
    report: tearsheet.Report, tmp_path: Path
) -> None:
    json_file, html_file = tearsheet.write(report, tmp_path)
    assert "With the drawdown ladder and kill switch" in html_file.read_text(encoding="utf-8")
    loaded = json.loads(json_file.read_text(encoding="utf-8"))
    assert {g["name"] for g in loaded["gates"]} == RULES
    assert loaded["coverage"] == "full"
    assert loaded["assumed_lines"], "costs before 2019 use assumed brokerage and DP rates"
    for line in loaded["assumed_lines"]:
        assert 0 <= line["share_of_total_cost"] <= 1
    assert "tax_assumed" in loaded
    page = html_file.read_text(encoding="utf-8")
    for name in RULES:
        assert name in page


def test_the_cost_config_is_not_changed_by_the_stress() -> None:
    before = CostsConfig.load()
    stressed = bt.stressed_costs(before)
    assert before == CostsConfig.load()
    args = ("buy", 100, 1000, "NSE_EQ_DELIVERY")
    assert charges(*args, date(2010, 1, 4), stressed, instrument="share").brokerage == Decimal(
        "500.00"
    )
    assert charges(*args, date(2020, 1, 6), stressed, instrument="share").brokerage == Decimal(
        "20.00"
    )


# --- golden ---------------------------------------------------------------------------------------


def test_the_default_capital_is_the_protected_paper_capital(run: bt.BacktestRun) -> None:
    assert run.capital == Decimal(1_000_000)


@pytest.mark.golden
def test_golden_backtest(data: bt.MarketData) -> None:
    """Deterministic synthetic data. A change here is a change to money math: explain it."""
    run = bt.backtest(
        "index_trend_filter",
        data,
        coverage=Coverage.FULL,
        experiment="t",
        capital=Decimal(100_000),
    )

    def got(value: float) -> object:
        return pytest.approx(value, rel=1e-6)

    assert len(run.fills) == GOLDEN["fills"]
    assert run.equity[-1][1] == got(GOLDEN["final_equity"])
    assert float(run.tax_paid) == got(GOLDEN["tax_paid"])


# Changed by P1-12 fix 6 (was 67 fills, 94535.0373, 1023.69): the sleeve now holds its 40%
# capital share and no more, the rest in cash, so it trades less money and loses less in the fall.
# Changed again by fixes 2 and 3 (was 60, 97857.2135, 605.85): every order now passes the gate. The
# first build goes in one day, and a buy is sized at its limit price, so its last shares follow.
GOLDEN = {"fills": 66, "final_equity": 97812.5422, "tax_paid": 605.39}


@pytest.mark.parametrize(("drawdown", "status"), [(0.30, gates.FAIL), (0.20, gates.PASS)])
def test_the_index_drawdown_is_scaled_by_the_capital_share(drawdown: float, status: str) -> None:
    # Sharpe is lower, so only the drawdown can pass: it must beat 40% x 0.6 = 24%, not 40%
    judged = SimpleNamespace(
        metrics=SimpleNamespace(sharpe=0.1, max_drawdown=drawdown),
        bench=SimpleNamespace(sharpe=0.5, max_drawdown=0.40),
        share=0.6,
    )
    assert validation._Judged._benchmark_gate(judged).status == status  # type: ignore[arg-type]


# --- the build plan and the gate inside the backtest (rules rewrite, fixes 2 and 3) -------------


def _bought_names(run: bt.BacktestRun, through: int) -> set[str]:
    first = min(f.date for f in run.fills)
    days = [d for d, _ in run.equity if d >= first][:through]
    return {f.symbol for f in run.fills if f.side == "buy" and f.date in days}


def test_a_first_build_reaches_fifteen_names_within_the_plan() -> None:
    run = bt.backtest("nifty200_momentum", make_momentum(), coverage=Coverage.FULL, experiment="t")
    assert len(_bought_names(run, 5) - {ON, OFF}) >= 15
    assert run.notes["buy_without_surveillance_history"] > 0


def test_be_shares_are_not_bought() -> None:
    data = make_momentum()
    barred = ["S00", "S01", "S02"]
    prices = data.prices.drop("key").with_columns(
        pl.when(pl.col("symbol").is_in(barred))
        .then(pl.lit("BE"))
        .otherwise(pl.col("series"))
        .alias("series")
    )
    be = bt.market_data(
        prices, data.features, data.sessions, universe=data.universe, sectors=data.sectors
    )
    run = bt.backtest("nifty200_momentum", be, coverage=Coverage.FULL, experiment="t")
    assert not {f.symbol for f in run.fills if f.side == "buy"} & set(barred)
    assert run.notes["gate:surveillance_flag"] > 0


def _crash_data() -> bt.MarketData:
    """A long rise, then a fall too fast for the trend filter: 40% in 25 sessions."""
    days = _sessions(date(2006, 1, 2), 700)
    drift = np.full(700, 0.001)
    drift[500:525] = -0.02
    close = 100 * np.exp(np.cumsum(drift))
    prices = pl.concat([_bars(ON, days, close), _bars(OFF, days, np.full(700, 1000.0))])
    return bt.market_data(prices, FeatureView(compute_features(prices, days)), days)


@pytest.fixture
def all_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole book in the index ETF and no disaster stop, so the ladder is what acts."""
    monkeypatch.setattr(bt, "capital_share", lambda _name: 1.0)
    real = bt._Book.__init__

    def no_stops(self: Any, *args: Any) -> None:
        real(self, *args)
        self.stops_on = False

    monkeypatch.setattr(bt._Book, "__init__", no_stops)
    monkeypatch.setattr(bt._Decider, "_etf_budget", lambda self, chosen, day: 1.0)


def test_the_kill_switch_sells_moves_to_cash_funds_and_restarts(all_in: None) -> None:
    data = _crash_data()
    run = bt.backtest("index_trend_filter", data, coverage=Coverage.FULL, experiment="t")
    assert run.notes["kill_switch_halt"] >= 1 and run.notes["restart"] >= 1
    sold = next(f for f in run.fills if f.side == "sell" and f.symbol == ON and f.reason == "kill")
    at = data.sessions.index(sold.date)
    parked = [f for f in run.fills if f.side == "buy" and f.symbol == OFF and f.date >= sold.date]
    assert parked and parked[0].reason == "kill"
    # nothing of the strategy is bought for 21 sessions after the halt
    bought = [
        f.date for f in run.fills if f.side == "buy" and f.symbol == ON and f.date > sold.date
    ]
    assert not bought or data.sessions.index(bought[0]) - at >= 20


def test_the_judged_run_has_no_ladder_and_no_kill(all_in: None) -> None:
    run = bt.backtest(
        "index_trend_filter", _crash_data(), coverage=Coverage.FULL, experiment="t", ladder=False
    )
    assert not run.notes["kill_switch_halt"]
    assert not [f for f in run.fills if f.reason == "kill"]


def test_validate_judges_without_the_ladder_and_reports_the_run_with_it(
    report: tearsheet.Report,
) -> None:
    found = report.data["with_ladder"]
    assert set(found) >= {"sharpe", "max_drawdown", "cagr"}


def test_a_split_rescales_a_planned_name_not_yet_held() -> None:
    days = _sessions(date(2006, 1, 2), 3)
    bars = {
        d: bt.Bar("AAA", 100, 101, 99, 100, 100, factor)
        for d, factor in zip(days, (1, 2, 2), strict=True)
    }
    decider = SimpleNamespace(
        plan=BuildPlan({"AAA": 10}), data=SimpleNamespace(bars={"AAA": bars}, days={"AAA": days})
    )
    for day in days[1:]:  # once, on the day of the split, not again after it
        bt._Decider.split(decider, day)  # type: ignore[arg-type]
    assert decider.plan.targets == {"AAA": 20}


def _slide_data(fall: float, *, no_bar: date | None = None) -> bt.MarketData:
    """A long rise, then `fall` over 25 sessions, then flat."""
    days = _sessions(date(2006, 1, 2), 700)
    drift = np.full(700, 0.001)
    drift[500:525] = np.log(1 - fall) / 25
    drift[525:] = 0.0
    close = 100 * np.exp(np.cumsum(drift))
    prices = pl.concat([_bars(ON, days, close), _bars(OFF, days, np.full(700, 1000.0))])
    view = FeatureView(compute_features(prices, days))
    if no_bar:
        prices = prices.filter(~((pl.col("symbol") == ON) & (pl.col("date") == no_bar)))
    return bt.market_data(prices, view, days)


def test_at_15_percent_down_the_book_is_sold_to_half_the_running_share(all_in: None) -> None:
    run = bt.backtest(
        "index_trend_filter", _slide_data(0.18), coverage=Coverage.FULL, experiment="t"
    )
    assert run.notes["rung_sell_down"] == 1 and not run.notes["kill_switch_halt"]
    assert [f for f in run.fills if f.side == "sell" and f.reason == "rung"]


def test_the_judged_run_has_no_rung(all_in: None) -> None:
    run = bt.backtest(
        "index_trend_filter",
        _slide_data(0.18),
        coverage=Coverage.FULL,
        experiment="t",
        ladder=False,
    )
    assert not run.notes["rung_sell_down"]
    assert not [f for f in run.fills if f.reason == "rung"]


def test_a_session_with_no_price_does_not_end_the_backtest_sell_down(all_in: None) -> None:
    data = _slide_data(0.18)
    run = bt.backtest("index_trend_filter", data, coverage=Coverage.FULL, experiment="t")
    filled = next(f.date for f in run.fills if f.reason == "rung")
    decided = data.sessions[data.sessions.index(filled) - 1]
    gap = bt.backtest(
        "index_trend_filter",
        _slide_data(0.18, no_bar=decided),
        coverage=Coverage.FULL,
        experiment="t",
    )
    assert [f for f in gap.fills if f.reason == "rung"]


def _first_rung_sell(data: bt.MarketData) -> date:
    run = bt.backtest("index_trend_filter", data, coverage=Coverage.FULL, experiment="t")
    return next(f.date for f in run.fills if f.reason == "rung")


def test_the_backtest_sends_no_order_on_an_ex_date(all_in: None) -> None:
    data = _slide_data(0.18)
    filled = _first_rung_sell(data)
    run = bt.backtest(
        "index_trend_filter",
        replace(data, ex_dates=frozenset({(ON, filled)})),
        coverage=Coverage.FULL,
        experiment="t",
    )
    assert not [f for f in run.fills if f.date == filled and f.symbol == ON]
    assert [f for f in run.fills if f.reason == "rung" and f.date > filled]


def test_a_backtest_forced_sell_fills_through_a_4_percent_gap(all_in: None) -> None:
    data = _slide_data(0.18)
    filled = _first_rung_sell(data)
    before = data.bars[ON][data.sessions[data.sessions.index(filled) - 1]]
    bars = data.bars[ON]
    gapped = before.close * 0.96
    bars[filled] = replace(bars[filled], open=gapped, high=gapped, low=gapped)
    assert _first_rung_sell(data) == filled


def test_ex_dates_are_the_announced_ones_not_the_ones_guessed_from_prices() -> None:
    rows = pl.DataFrame(
        {
            "symbol": ["A", "B", "C"],
            "ex_date": [date(2020, 1, 6)] * 3,
            "status": ["applied", "inferred", "rejected"],
        }
    )
    day = date(2020, 1, 6)
    assert ex_dates(rows, None) == {("A", day), ("C", day)}


def test_an_ex_date_filed_under_a_companys_new_name_reaches_its_old_one() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["X", "X"],
            "symbol": ["OLDNAME", "NEWNAME"],
            "valid_from": [date(2010, 1, 1), date(2024, 1, 1)],
            "valid_to": [date(2023, 12, 31), None],
            "as_of": [date(2010, 1, 1), date(2024, 1, 1)],
        }
    )
    rows = pl.DataFrame(
        {"symbol": ["NEWNAME"], "ex_date": [date(2020, 1, 6)], "status": ["applied"]}
    )
    assert ("X", date(2020, 1, 6)) in ex_dates(rows, history)


def test_a_tax_bill_sells_nothing_on_its_ex_date(all_in: None) -> None:
    data = _slide_data(0.18)
    day = data.sessions[300]
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, replace(data, ex_dates=frozenset({(ON, day)})), CostsConfig.load())
    book.buy(ON, 100, data.sessions[299], "test")
    book.cash, book.liability = Decimal(0), Decimal(5_000)
    book.start_day(day)
    assert not book.pay_tax(day) and not [f for f in run.fills if f.side == "sell"]
    assert book.liability == Decimal(5_000)


@pytest.mark.parametrize(
    ("shares", "merged", "cut", "stressed"),
    [(100, False, 0.35, False), (100, True, 0.0, False), (5_000, False, 0.0, True)],
)
def test_the_backtest_marks_a_held_name_with_no_bar(
    shares: int, merged: bool, cut: float, stressed: bool
) -> None:
    """A small unknown holding is cut 35%; a merged one is not; over 20% of the book is stress."""
    data = _slide_data(0.0, no_bar=_slide_data(0.0).sessions[600])
    if merged:
        data = replace(data, merged=lambda _day: frozenset({ON}))
    day = data.sessions[600]
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, data, CostsConfig.load())
    book.buy(ON, shares, data.sessions[599], "test")
    held = book.held[ON]
    before = book.cash + held.value
    book.start_day(day)
    book.mark(day)
    assert book.stressed is stressed
    assert float(before - book.equity()) == pytest.approx(cut * float(held.value))


def test_a_merged_holding_sold_at_the_end_is_a_taxed_trade() -> None:
    data = _slide_data(0.0)
    days = data.sessions
    data = replace(data, merged=lambda _day: frozenset({ON}))
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, data, CostsConfig.load())
    book.buy(ON, 100, days[1], "test")
    book.start_day(days[-1])
    del data.bars[ON][days[-1]]
    book.liquidate(days[-1])
    assert [f for f in run.fills if f.side == "sell"] and run.trades


def test_a_long_stuck_holding_keeps_its_last_volatility_estimate() -> None:
    data = _slide_data(0.18)
    days = data.sessions
    for day in days[550:]:
        del data.bars[ON][day]
    data = replace(
        data, prices=data.prices.filter((pl.col("key") != ON) | (pl.col("date") < days[550]))
    )
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, data, CostsConfig.load())
    book.buy(ON, 100, days[500], "test")
    decider = bt._Decider(bt.STRATEGIES["index_trend_filter"](), data, book, ladder=True)
    before = decider._covariance([ON, OFF], days[549])
    book.start_day(days[-1])
    book.mark(days[-1])
    after = decider._covariance([ON, OFF], days[-1])
    assert before is not None and after is not None and len(after.symbols) == 2
    on = after.symbols.index(ON)
    was = before.symbols.index(ON)
    assert after.matrix[on][on] == pytest.approx(before.matrix[was][was])


@given(st.integers(0, 2**32 - 1), st.integers(1, 6), st.integers(1, 3))
def test_adding_stuck_names_keeps_the_covariance_valid(seed: int, n: int, stuck: int) -> None:
    """The gate refuses every buy on a matrix that is not positive semi-definite."""
    rng = np.random.default_rng(seed)
    returns = rng.normal(0.0, 0.02, (60, n)) + rng.normal(0.0, 0.015, (60, 1))
    matrix = (returns.T @ returns / 60 * 252).tolist()
    names = [f"N{i}" for i in range(n)]
    held = {f"S{i}": 0.3 * (i + 1) for i in range(stuck)}
    keys, rows = bt.with_stuck(names, matrix, held)
    assert keys == [*names, *held]
    assert np.linalg.eigvalsh(np.array(rows)).min() > -1e-9
    for i, key in enumerate(keys):
        assert rows[i][i] == pytest.approx(held.get(key, matrix[i][i] if i < n else 0.0))
    assert all(rows[i][j] >= 0 for i in range(n) for j in range(n, len(keys)) if min(matrix[i]) > 0)


def test_a_stuck_name_replaces_its_own_shrunk_estimate() -> None:
    keys, rows = bt.with_stuck(["A", "S"], [[0.04, 0.0], [0.0, 1e-6]], {"S": 0.09})
    assert keys == ["A", "S"]
    assert np.array(rows) == pytest.approx(np.array([[0.04, 0.06], [0.06, 0.09]]))


# -- fix 11 wiring in the backtest: each fails if the line it covers is removed -----------------


def _stuck_book(shares: int, *, merged: bool = False) -> tuple[bt._Book, bt._Decider, list[date]]:
    """A book holding `ON`, which has no bar from session 600."""
    data = _slide_data(0.0)
    days = data.sessions
    for day in days[600:]:
        del data.bars[ON][day]
    if merged:
        data = replace(data, merged=lambda _day: frozenset({ON}))
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, data, CostsConfig.load())
    book.buy(ON, shares, days[599], "test")
    book.start_day(days[600])
    book.mark(days[600])
    decider = bt._Decider(bt.STRATEGIES["index_trend_filter"](), data, book, ladder=True)
    decider.today = days[600]
    return book, decider, days


def test_a_merged_name_is_never_written_off() -> None:
    book, _, days = _stuck_book(100, merged=True)
    book.data = replace(book.data, delisted=lambda _day: frozenset({ON}))
    book.mark(days[650])
    assert ON in book.held and not book.run.notes["written_off_no_price"]


def test_a_name_first_missing_on_the_last_session_is_marked_there() -> None:
    data = _slide_data(0.0)
    day = data.sessions[600]
    run = bt.BacktestRun("index_trend_filter", Coverage.FULL, "t", Decimal(1_000_000))
    book = bt._Book(run, data, CostsConfig.load())
    book.buy(ON, 100, data.sessions[599], "test")
    del data.bars[ON][day]
    before = book.cash + book.held[ON].value
    book.start_day(day)
    book.liquidate(day)
    assert float(before - book.equity()) == pytest.approx(0.35 * float(book.held[ON].value))


@pytest.mark.parametrize(("stressed", "restarts"), [(True, False), (False, True)])
def test_marks_under_stress_neither_restart_nor_raise_the_peak(
    stressed: bool, restarts: bool
) -> None:
    book, decider, _ = _stuck_book(100)
    book.stressed = stressed
    decider.halted_at, decider.peak = 0, Decimal(1_000_000)
    assert decider._halting(Decimal(1_100_000), bt.RESTART_SESSIONS) is restarts
    assert decider.peak == Decimal(1_000_000 if stressed else 1_100_000)


def test_the_backtest_gate_is_told_of_stuck_names_and_stress() -> None:
    for stressed, bought in ((False, True), (True, False)):
        book, decider, days = _stuck_book(100)
        book.stressed = stressed
        orders = decider._gated([(OFF, 10)], days[600], days[601], build=None, reason="t")
        assert bool(orders) is bought


def test_the_backtest_sell_down_counts_a_stuck_name_in_full() -> None:
    """Equity 1,000, cap 30%: 300 allowed, 200 of it taken by the stuck name at full price."""
    day = date(2020, 1, 6)
    book = SimpleNamespace(
        held={"S": SimpleNamespace(qty=2), "A": SimpleNamespace(qty=5)},
        stuck={"S": (Decimal(100), Decimal(65))},
        equity=lambda: Decimal(1000),
    )
    decider = SimpleNamespace(
        book=book,
        today=day,
        share=0.6,
        data=SimpleNamespace(bars={"A": {day: SimpleNamespace(close=100.0)}, "S": {}}),
        limits=SimpleNamespace(kill_switch=SimpleNamespace(safe_etf="SAFE")),
    )
    assert bt._Decider._rung_sells(decider) == [("A", -4)]  # type: ignore[arg-type]


@pytest.mark.parametrize("stressed", [True, False])
def test_a_rebalance_under_stress_lifts_no_rung(
    stressed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    book, decider, days = _stuck_book(100)
    book.stressed, decider.rung, decider.peak = stressed, "active", book.equity()
    signals = pl.DataFrame(schema=SIGNAL_SCHEMA)
    view = SimpleNamespace(no_view=None, signals=signals)
    monkeypatch.setattr(decider, "due", lambda *_: True)
    monkeypatch.setattr(decider.strategy, "evaluate", lambda *_: view)
    monkeypatch.setattr(decider, "_make_plan", lambda *_: None)
    decider.orders(days[600], days[601], 600)
    assert decider.rung == ("active" if stressed else "")
