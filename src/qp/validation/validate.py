"""PROTECTED. One command's worth of work: run, perturb, stress and judge a strategy (P1-03).

Walk-forward: the strategies have no fitted parameters, so this is one continuous point-in-time run,
each decision using only what was known at its close, reported as calendar-year folds.

Every run that is not refused is recorded through `qp.validation.trials`: the trials are declared
before they are made, and the deflated Sharpe ratio is judged against the count they leave.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import polars as pl
import yaml

from qp.coverage import Coverage, require_full
from qp.features.compute import MONTH, compute_features
from qp.strategies.base import load_strategy_config
from qp.validation import backtest as bt
from qp.validation import costs, cpcv, dsr, gates, tearsheet, trials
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
            ex_dates=data.ex_dates,
            merged=data.merged,
            sectors=data.sectors,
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

    def __init__(  # noqa: PLR0917 (one run's inputs)
        self,
        name: str,
        data: bt.MarketData,
        rules: dict[str, Any],
        benchmark: pl.DataFrame | None,
        benchmark_note: str,
        trial: trials.Trial,
        base: bool,
        **run_args: Any,
    ) -> None:
        gate = rules["backtest_gate"]
        # the idle cash of a sleeve makes its drawdown smaller: the limit and the index's
        # drawdown are scaled with it (fix 6)
        self.share = bt.capital_share(name)
        self.run = bt.backtest(name, data, ladder=False, **run_args)
        self.metrics = gates.metrics(self.run.equity)
        start = self.metrics.start
        trial.sharpes.append(self.metrics.sharpe)
        if base:
            trial.sharpe_wf, trial.max_dd = self.metrics.sharpe, self.metrics.max_drawdown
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
        self.curves = [self.run.equity]  # the base, then each perturbation
        for variant in changed:
            moved, strategy = _perturbed(name, data, variant)
            run = bt.backtest(name, moved, strategy=strategy, ladder=False, **run_args)
            found = gates.metrics([p for p in run.equity if p[0] >= start])
            trial.sharpes.append(found.sharpe)
            self.curves.append(run.equity)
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
        allowed = round(float(gate["max_drawdown_max"]) * self.share, 10)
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
            # replaced by `deflate`, once every trial of this run has been counted
            gates.check("deflated_sharpe", False, "not computed", rate_dependent=True),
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
                own.max_drawdown <= allowed,
                f"{own.max_drawdown:.1%}, at most {allowed:.0%} "
                f"({float(gate['max_drawdown_max']):.0%} x {self.share:g} capital share)",
                rate_dependent=True,
            ),
            self._benchmark_gate(),
            gates.tax_complete(
                run.untaxed_by_year, include_tax=bool(rules["costs"]["include_tax"])
            ),
        ]
        return out

    def deflate(self, floor: float, count: int, sharpes: list[float]) -> dsr.Deflated | None:
        """Set the deflated Sharpe gate from the whole trial count."""
        values = np.array([v for _, v in self.run.equity])
        found: dsr.Deflated | None = None
        try:
            found = dsr.deflated_sharpe(
                values[1:] / values[:-1] - 1, trials=count, trial_sharpes=sharpes
            )
        except ValueError as error:
            detail = f"not computed: {error}"
        else:
            detail = (
                f"DSR {found.dsr:.3f}, at least {floor}; {count} trials, the best of no skill "
                f"expected at Sharpe {found.benchmark_sharpe * dsr.PERIODS**0.5:.2f}"
            )
        ok = found is not None and found.dsr >= floor
        for i, gate in enumerate(self.gates):
            if gate.name == "deflated_sharpe":
                self.gates[i] = gates.check(gate.name, ok, detail, rate_dependent=True)
        return found

    def overfitting(self) -> dict[str, Any]:
        """PBO over the base and its perturbations, on the days they all hold."""
        by_day = [dict(curve) for curve in self.curves]
        days = sorted(set.intersection(*(set(curve) for curve in by_day)))
        values = np.array([[curve[d] for curve in by_day] for d in days])
        try:
            found = cpcv.pbo(values[1:] / values[:-1] - 1)
        except ValueError as error:
            return {"probability": None, "note": str(error)}
        return {
            **asdict(found),
            "note": "over the base and perturbation runs; no parameter is fitted or searched",
        }

    def _benchmark_gate(self) -> gates.Gate:
        if self.bench is None:
            return gates.check("benchmark", False, self.bench_note, rate_dependent=True)
        own, bench = self.metrics, self.bench
        index_drawdown = bench.max_drawdown * self.share
        return gates.check(
            "benchmark",
            own.sharpe > bench.sharpe or own.max_drawdown < index_drawdown,
            f"Sharpe {own.sharpe:.2f} vs {bench.sharpe:.2f}, max drawdown "
            f"{own.max_drawdown:.1%} vs {index_drawdown:.1%} (Nifty 50 TRI x {self.share:g} "
            "capital share, either one)",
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
    log: trials.TrialLog,
    benchmark_note: str = "Nifty 50 TRI is not held",
    experiment: str | None = None,
    capital: Decimal | None = None,
) -> tearsheet.Report:
    """Judge strategy `name` and record the attempt in `log`. `coverage` has no default: anything
    but `full` raises before a return is computed, and nothing is recorded. `benchmark` is date,
    value of the Nifty 50 total return index, or None."""
    experiment = experiment or f"validate {name}"
    require_full(coverage, experiment)
    if benchmark is not None and benchmark["date"].max() >= holdout_start():  # type: ignore[operator]
        raise bt.HoldoutLeakError("the benchmark holds rows from the holdout")
    if name not in bt.STRATEGIES:
        raise bt.BacktestError(f"unknown strategy {name!r}; known: {sorted(bt.STRATEGIES)}")
    bt._check_coverage(data, name, experiment)
    rules = yaml.safe_load(bt.VALIDATION_FILE.read_text(encoding="utf-8"))
    changed, _ = variants(name, float(rules["backtest_gate"]["param_perturbation"]))
    params = {
        **load_strategy_config(name).params,
        "capital": "default" if capital is None else str(capital),
        "data_from": str(data.sessions[0]) if data.sessions else "",
        "data_to": str(data.sessions[-1]) if data.sessions else "",
    }
    trial = log.start(
        name, params, Coverage(coverage).value, trials=2 + len(changed)
    )  # and the run with the ladder
    try:
        report = _judge_run(
            name,
            data,
            trial,
            rules,
            (benchmark, benchmark_note),
            coverage=coverage,
            experiment=experiment,
            capital=capital,
        )
    except BaseException as error:
        trial.finish("crashed", notes=f"{type(error).__name__}: {error}"[:500])
        raise
    found = report.data["deflated_sharpe"]
    pbo = report.data["pbo"]["probability"]
    metrics = report.data["metrics"]
    trial.finish(
        "completed",
        dsr=found.get("dsr"),
        passed=report.exit_code == 0,
        notes="; ".join(f"{g.name}={g.status}" for g in report.gates if g.status != gates.PASS),
        metrics={
            "cagr": metrics.cagr,
            "total_return": metrics.total_return,
            "trials_total": float(found["trials"]),
            **({} if pbo is None else {"pbo": pbo}),
        },
        sheet=tearsheet.payload(report),
    )
    return report


def _deflated_data(found: dsr.Deflated | None, trial: trials.Trial) -> dict[str, Any]:
    if found is None:
        return {"trials": trial.log.trial_count()}
    expected = found.benchmark_sharpe * dsr.PERIODS**0.5
    return {
        **asdict(found),
        "annualised_sharpe_expected_of_no_skill": expected,
        "variance_rule": "house rule, not in the paper (ADR 0025): the variance is the larger of "
        "the cross-trial variance and the floor (one Sharpe estimate's); the gate uses it",
    }


def _judge_run(
    name: str,
    data: bt.MarketData,
    trial: trials.Trial,
    rules: dict[str, Any],
    bench: tuple[pl.DataFrame | None, str],
    **args: Any,
) -> tearsheet.Report:
    config = costs.CostsConfig.load()
    floor = float(rules["backtest_gate"]["deflated_sharpe_min"])
    data = bt.loaded(data, bt.STRATEGIES[name]())  # read the stored features once, not per run
    benchmark, note = bench
    base = _Judged(
        name, data, rules, benchmark, note, config=config, trial=trial, base=True, **args
    )

    def deflate(judged: _Judged) -> dsr.Deflated | None:
        return judged.deflate(
            floor, trial.log.trial_count(), trial.log.trial_sharpes() + trial.sharpes
        )

    deflate(base)
    share = tearsheet.assumed_share(base.run)
    high: _Judged | None = None
    early = base.metrics.start < bt.STRESS_UNTIL
    if early and any(g.rate_dependent and g.status == gates.PASS for g in base.gates):
        trial.declare(1 + len(base.perturbation))
        high = _Judged(
            name,
            data,
            rules,
            benchmark,
            note,
            config=bt.stressed_costs(config),
            trial=trial,
            base=False,
            **args,
        )
    found = deflate(base)  # again: the rerun's trials count against the base run too
    stress: dict[str, Any] | None = None
    if high is not None:
        deflate(high)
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
    # the gates above are on the run without the ladder; this one is what paper is tracked against
    tracked = bt.backtest(name, data, config=config, **args)
    measured = gates.metrics(tracked.equity)
    report.data["with_ladder"] = {
        "sharpe": measured.sharpe,
        "max_drawdown": measured.max_drawdown,
        "cagr": measured.cagr,
        "halts": tracked.notes["kill_switch_halt"],
    }
    report.data["run_id"] = trial.run_id
    report.data["deflated_sharpe"] = _deflated_data(found, trial)
    report.data["pbo"] = base.overfitting()
    fitted = bool(getattr(bt.STRATEGIES[name](), "fitted_parameters", False))
    if fitted:  # fail closed: the harness does not yet run a fit through `cpcv.cross_validate`
        report.gates.append(
            gates.check("cpcv", False, "fitted parameters, and the harness cannot run CPCV yet")
        )
    return report
