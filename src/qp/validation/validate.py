"""PROTECTED. One command's worth of work: run, perturb, stress and judge a strategy (P1-03).

Walk-forward: the strategies have no fitted parameters, so this is one continuous point-in-time run,
each decision using only what was known at its close, reported as calendar-year folds.

P1-04 adds the trial-ledger row and the MLflow run, with `Report.data["coverage"]`, at the marked
place in `validate`. Until then the deflated Sharpe gate fails.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import polars as pl
import yaml

from qp.coverage import Coverage, require_full
from qp.features.compute import MONTH, compute_features
from qp.strategies.base import load_strategy_config
from qp.validation import backtest as bt
from qp.validation import costs, gates, tearsheet
from qp.validation.holdout import holdout_start

Variant = tuple[str, dict[str, int], int | None]  # label, feature windows, top_n
_MAX_STALE_DAYS = 10  # the longest the benchmark may carry a value
_TWO = 2  # the fewest points that make a curve


def variants(name: str, step: float) -> tuple[list[Variant], list[str]]:
    """Every numeric parameter `step` down and up, one at a time, and the parameters that have no
    way to be perturbed (which fails the gate)."""
    trend = load_strategy_config("index_trend_filter").params
    params = load_strategy_config(name).params
    merged: dict[str, Any] = {**trend, **params}
    out: list[Variant] = []
    unknown: list[str] = []
    for key, value in merged.items():
        if isinstance(value, str):
            continue
        for factor in (1 - step, 1 + step):
            if key == "ma_days":
                size = round(value * factor)
                out.append((f"ma_days={size}", {"ma200_dist": size}, None))
            elif key == "lookback_months":
                window = {f"ret_{value}m": round(value * MONTH * factor)}
                out.append((f"lookback_months={value * factor:g}", window, None))
            elif key == "lookbacks_months":
                for months in value:
                    window = {f"ret_{months}m_skip1": round(months * MONTH * factor)}
                    out.append((f"lookbacks_months[{months}]={months * factor:g}", window, None))
            elif key == "skip_recent_months":
                size = round(value * MONTH * factor)
                out.append((f"skip_recent_months={value * factor:g}", {"skip": size}, None))
            elif key == "top_n":
                size = round(value * factor)
                out.append((f"top_n={size}", {}, size))
            else:
                unknown.append(key)
                break
    return out, unknown


def _perturbed(name: str, data: bt.MarketData, variant: Variant) -> tuple[bt.MarketData, Any]:
    _, windows, top_n = variant
    strategy = bt.STRATEGIES[name]()
    if top_n is not None:
        strategy.top_n = top_n
    if not windows:
        return data, strategy
    names = set(windows) - {"skip"}
    if "skip" in windows:
        names |= {f"ret_{m}_skip1" for m in ("3m", "6m", "12m")}
    prices = data.prices.drop("security_key", strict=False).rename({"key": "security_key"})
    rows = compute_features(prices, data.sessions, windows).filter(
        pl.col("feature_name").is_in(sorted(names))
    )
    return (
        bt.market_data(
            prices,
            data.features.replacing(rows, names),
            data.sessions,
            universe=data.universe,
            delisted=data.delisted,
        ),
        strategy,
    )


def _benchmark_curve(
    benchmark: pl.DataFrame, days: list[date]
) -> tuple[list[tuple[date, float]] | None, str]:
    """The index on each of `days`, carrying the last value over a missing day of up to 10."""
    joined = pl.DataFrame({"date": days}).join_asof(
        benchmark.sort("date").with_columns(pl.col("date").alias("on")), on="date"
    )
    stale = joined.filter(
        pl.col("value").is_null()
        | ((pl.col("date") - pl.col("on")).dt.total_days() > _MAX_STALE_DAYS)
    )
    if not stale.is_empty():
        return None, f"Nifty 50 TRI is not held for {stale.height} sessions from {stale['date'][0]}"
    return list(zip(days, joined["value"].to_list(), strict=True)), ""


class _Judged:
    """One run with its perturbations, judged against every rule."""

    def __init__(
        self,
        name: str,
        data: bt.MarketData,
        rules: dict[str, Any],
        benchmark: pl.DataFrame | None,
        benchmark_note: str,
        **run_args: Any,
    ) -> None:
        gate = rules["backtest_gate"]
        self.run = bt.backtest(name, data, **run_args)
        self.metrics = gates.metrics(self.run.equity)
        start = self.metrics.start
        self.bench: gates.Metrics | None = None
        self.bench_curve: list[tuple[date, float]] | None = None
        self.bench_note = benchmark_note
        if benchmark is not None:
            self.bench_curve, self.bench_note = _benchmark_curve(
                benchmark, [d for d, _ in self.run.equity]
            )
        if self.bench_curve is not None:
            self.bench = gates.metrics(self.bench_curve)
        changed, self.unknown = variants(name, float(gate["param_perturbation"]))
        self.perturbation: list[dict[str, Any]] = []
        for variant in changed:
            moved, strategy = _perturbed(name, data, variant)
            run = bt.backtest(name, moved, strategy=strategy, **run_args)
            found = gates.metrics([p for p in run.equity if p[0] >= start])
            self.perturbation.append(
                {
                    "label": variant[0],
                    "sharpe": found.sharpe,
                    "cagr": found.cagr,
                    "max_drawdown": found.max_drawdown,
                }
            )
        self.gates = self._judge(rules)

    def _judge(self, rules: dict[str, Any]) -> list[gates.Gate]:
        gate, own, run = rules["backtest_gate"], self.metrics, self.run
        years = (own.end - own.start).days / 365.25
        need = float(rules["data"]["min_history_years"])
        missing = [
            period
            for period in rules["data"]["must_include_periods"]
            if not (
                own.start <= date.fromisoformat(period.split("/")[0])
                and own.end >= date.fromisoformat(period.split("/")[1])
            )
        ]
        worst = min((v["sharpe"] for v in self.perturbation), default=None)
        floor = float(gate["perturbed_sharpe_min"])
        out = [
            gates.check("data_coverage", True, f"coverage stamp: {run.coverage.value}"),
            gates.check(
                "min_history_years", years >= need, f"{years:.1f} years, {need:g} required"
            ),
            gates.check(
                "must_include_periods",
                not missing,
                f"missing: {', '.join(missing)}" if missing else "all covered",
            ),
            gates.check(
                "walk_forward_sharpe",
                own.sharpe >= float(gate["walk_forward_sharpe_min"]),
                f"{own.sharpe:.2f}, at least {gate['walk_forward_sharpe_min']}",
                rate_dependent=True,
            ),
            gates.check(
                "deflated_sharpe",
                False,
                f"not computed: needs the trial ledger of P1-04 (at least "
                f"{gate['deflated_sharpe_min']})",
            ),
            gates.check(
                "perturbed_sharpe",
                not self.unknown and worst is not None and worst >= floor,
                f"cannot perturb {self.unknown}"
                if self.unknown
                else f"lowest {worst:.2f} of {len(self.perturbation)} runs, at least {floor}",
                rate_dependent=True,
            ),
            gates.check(
                "max_drawdown",
                own.max_drawdown <= float(gate["max_drawdown_max"]),
                f"{own.max_drawdown:.1%}, at most {float(gate['max_drawdown_max']):.0%}",
                rate_dependent=True,
            ),
            self._benchmark_gate(),
            gates.check(
                "tax_complete",
                bool(rules["costs"]["include_tax"]) and run.untaxed_gain <= 0,
                f"Rs {run.untaxed_gain:.2f} gain realised in funds whose tax is not modelled",
            ),
        ]
        return out

    def _benchmark_gate(self) -> gates.Gate:
        if self.bench is None:
            return gates.check("benchmark", False, self.bench_note, rate_dependent=True)
        own, bench = self.metrics, self.bench
        return gates.check(
            "benchmark",
            own.sharpe > bench.sharpe or own.max_drawdown < bench.max_drawdown,
            f"Sharpe {own.sharpe:.2f} vs {bench.sharpe:.2f}, max drawdown "
            f"{own.max_drawdown:.1%} vs {bench.max_drawdown:.1%} (Nifty 50 TRI, either one)",
            rate_dependent=True,
        )


def _folds(judged: _Judged) -> list[dict[str, Any]]:
    """Calendar-year folds of the one point-in-time run."""
    out = []
    curve = judged.run.equity
    bench = judged.bench_curve
    for year in sorted({d.year for d, _ in curve}):
        indices = [i for i, (d, _) in enumerate(curve) if d.year == year]
        span = slice(max(indices[0] - 1, 0), indices[-1] + 1)
        if len(curve[span]) < _TWO:
            continue
        own = gates.metrics(curve[span])
        row: dict[str, Any] = {
            "year": year,
            "return": own.total_return,
            "sharpe": own.sharpe,
            "max_drawdown": own.max_drawdown,
            "benchmark_return": None,
        }
        if bench is not None:
            row["benchmark_return"] = gates.metrics(bench[span]).total_return
        out.append(row)
    return out


def validate(
    name: str,
    data: bt.MarketData,
    *,
    coverage: Coverage | str,
    benchmark: pl.DataFrame | None,
    benchmark_note: str = "Nifty 50 TRI is not held",
    experiment: str | None = None,
    capital: Decimal | None = None,
) -> tearsheet.Report:
    """Judge strategy `name`. `coverage` has no default: anything but `full` raises before a
    return is computed. `benchmark` is date, value of the Nifty 50 total return index, or None."""
    experiment = experiment or f"validate {name}"
    require_full(coverage, experiment)
    if benchmark is not None and benchmark["date"].max() >= holdout_start():  # type: ignore[operator]
        raise bt.HoldoutLeakError("the benchmark holds rows from the holdout")
    rules = yaml.safe_load(bt.VALIDATION_FILE.read_text(encoding="utf-8"))
    config = costs.CostsConfig.load()
    if name in bt.STRATEGIES:  # read the stored features once, not once per run
        data = bt.loaded(data, bt.STRATEGIES[name]())
    args = {"coverage": coverage, "experiment": experiment, "capital": capital}
    base = _Judged(name, data, rules, benchmark, benchmark_note, config=config, **args)
    share = tearsheet.assumed_share(base.run)
    stress: dict[str, Any] | None = None
    early = base.metrics.start < bt.STRESS_UNTIL
    if early and any(g.rate_dependent and g.status == gates.PASS for g in base.gates):
        high = _Judged(
            name, data, rules, benchmark, benchmark_note, config=bt.stressed_costs(config), **args
        )
        again = {g.name: g for g in high.gates}
        for gate in base.gates:
            if gate.rate_dependent:
                gate.stressed = f"{again[gate.name].status}: {again[gate.name].detail}"
        stress = {
            "brokerage_percent_per_side": bt.STRESS_PERCENT,
            "before": bt.STRESS_UNTIL,
            "metrics": high.metrics,
            "cost_total": tearsheet.cost_summary(high.run)["total"],
        }
    for gate in base.gates:
        if gate.rate_dependent:
            gate.status = gates.qualify(gate.status, assumed_share=share)
    report = tearsheet.build(
        base.run,
        base.gates,
        metrics=base.metrics,
        benchmark=base.bench,
        folds=_folds(base),
        perturbation=base.perturbation,
        stress=stress,
        generated=datetime.now(UTC),
    )
    # P1-04: the trial-ledger row and the MLflow run go here, with report.data["coverage"].
    return report
