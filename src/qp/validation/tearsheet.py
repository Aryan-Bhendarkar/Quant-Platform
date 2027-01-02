"""PROTECTED. The tear sheet: what a run cost, earned and passed, as JSON and HTML."""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from qp.validation import costs, gates
from qp.validation.backtest import BacktestRun

_LIMITS = (
    "No dividends are credited (the benchmark is total return).",
    "Sharpe ratios use a zero risk-free rate; cash earns nothing.",
    "The judged run has no drawdown ladder or kill switch; the run with them is shown beside it.",
    "Surveillance history is missing: only BE and BZ shares are barred, other buys are counted.",
    "A held name with no price today is counted at its last close.",
    "Tax: no surcharge, no loss carried forward, charges not deducted from gains.",
)


@dataclass
class Report:
    gates: list[gates.Gate]
    data: dict[str, Any]

    @property
    def exit_code(self) -> int:
        return gates.exit_code(self.gates)


def _statutory(run: BacktestRun) -> Decimal:
    """What the rate table priced: charges and DP, without slippage or the top-up."""
    return sum((f.charges.total for f in run.fills), Decimal(0)) + sum(
        (s.total for _, s in run.settlements), Decimal(0)
    )


def _assumed(run: BacktestRun) -> dict[str, Decimal]:
    amounts: dict[str, Decimal] = {}
    lines: list[costs.Charges | costs.SettlementCharges] = [f.charges for f in run.fills]
    for item in [*lines, *(s for _, s in run.settlements)]:
        for name in item.assumed:
            amounts[name] = amounts.get(name, Decimal(0)) + getattr(item, name)
    return amounts


def assumed_share(run: BacktestRun) -> float:
    """The share of the rate-priced cost that comes from assumed rates (slippage is not a rate)."""
    total = _statutory(run)
    return float(sum(_assumed(run).values(), Decimal(0)) / total) if total else 0.0


def cost_summary(run: BacktestRun) -> dict[str, str]:
    """Rupees, as strings. `total` is everything a run paid to trade."""
    parts = {
        "charges": sum((f.charges.total for f in run.fills), Decimal(0)),
        "dp_charges": sum((s.total for _, s in run.settlements), Decimal(0)),
        "slippage": sum((f.slippage for f in run.fills), Decimal(0)),
        "top_up_to_minimum_per_side": sum((f.top_up for f in run.fills), Decimal(0)),
    }
    parts["total"] = sum(parts.values(), Decimal(0))
    return {name: str(value) for name, value in parts.items()}


def build(
    run: BacktestRun,
    judged: list[gates.Gate],
    *,
    metrics: gates.Metrics,
    benchmark: gates.Metrics | None,
    folds: Sequence[Mapping[str, Any]],
    perturbation: Sequence[Mapping[str, Any]],
    stress: Mapping[str, Any] | None,
    generated: datetime,
) -> Report:
    summary = cost_summary(run)
    total = Decimal(summary["total"])
    lines = [
        {
            "line": name,
            "rupees": str(amount),
            "share_of_total_cost": float(amount / total) if total else 0.0,
        }
        for name, amount in sorted(_assumed(run).items())
    ]
    taxes = [asdict(run.taxes[fy]) for fy in sorted(run.taxes)]
    data = {
        "strategy": run.strategy,
        "experiment": run.experiment,
        "generated": generated,
        "coverage": run.coverage.value,
        "capital": run.capital,
        "metrics": metrics,
        "final_value": run.equity[-1][1],
        "benchmark": benchmark,
        "costs": summary,
        "assumed_lines": lines,
        "assumed_share_of_rate_priced_cost": assumed_share(run),
        "tax_paid_with_cess": run.tax_paid,
        "tax_assumed": sorted({name for r in run.taxes.values() for name in r.assumed}),
        "taxes": taxes,
        "untaxed_fund_gain": run.untaxed_gain,
        "untaxed_fund_gain_by_year": run.untaxed_by_year,
        "written_off": run.written_off,
        "fills": len(run.fills),
        "stop_fills": sum(f.reason == "stop" for f in run.fills),
        "notes": dict(sorted(run.notes.items())),
        "brokerage_stress": stress,
        "perturbation": list(perturbation),
        "folds": list(folds),
        "not_modelled": list(_LIMITS),
    }
    return Report(judged, data)


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _plain(asdict(value))
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _cell(value: Any) -> str:
    text = f"{value:.4f}" if isinstance(value, float) else str(value)
    return f"<td>{html.escape(text)}</td>"


def _table(title: str, rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        return f"<h2>{html.escape(title)}</h2><p>none</p>"
    head = "".join(f"<th>{html.escape(str(k))}</th>" for k in rows[0])
    body = "".join("<tr>" + "".join(map(_cell, row.values())) + "</tr>" for row in rows)
    return f"<h2>{html.escape(title)}</h2><table><tr>{head}</tr>{body}</table>"


def _pairs(title: str, values: Mapping[str, Any] | None) -> str:
    return _table(title, [{"name": k, "value": v} for k, v in (values or {}).items()])


def render(report: Report) -> str:
    data = _plain(report.data)
    verdict = {0: "PASSED", 1: "FAILED", gates.QUALIFIED: "NOT A PLAIN PASS (assumed rates)"}[
        report.exit_code
    ]
    single = {
        k: v
        for k, v in data.items()
        if not isinstance(v, dict | list) and k not in ("strategy", "experiment")
    }
    parts = [
        "<!doctype html><meta charset='utf-8'><title>Tear sheet</title>",
        "<style>body{font-family:sans-serif;margin:2em}table{border-collapse:collapse}"
        "td,th{border:1px solid #999;padding:3px 8px;text-align:left}</style>",
        f"<h1>{html.escape(data['strategy'])}: {verdict}</h1>",
        _table("Backtest gate", [_plain(asdict(g)) for g in report.gates]),
        _pairs("Summary", single),
        _pairs("Strategy", data["metrics"]),
        _pairs("Nifty 50 TRI", data["benchmark"]),
        _pairs("Costs, rupees", data["costs"]),
        _table("Assumed rates used (ADR 0019)", data["assumed_lines"]),
        _table("Parameter perturbation", data["perturbation"]),
        _pairs("Deflated Sharpe ratio (per-day figures)", data.get("deflated_sharpe")),
        _pairs("Probability of backtest overfitting", data.get("pbo")),
        _table("Walk-forward folds (calendar years)", data["folds"]),
        _table("Capital-gains tax by financial year", data["taxes"]),
        _pairs("With the drawdown ladder and kill switch", data.get("with_ladder")),
        _pairs("At 0.50% brokerage before 2019-10-01", data["brokerage_stress"]),
        _pairs("Notes (counts)", data["notes"]),
        _table("Not modelled", [{"limit": text} for text in data["not_modelled"]]),
    ]
    return "\n".join(parts)


def payload(report: Report) -> dict[str, Any]:
    """The tear sheet as JSON-ready values."""
    out: dict[str, Any] = _plain(report.data)
    out["gates"] = [asdict(g) for g in report.gates]
    out["exit_code"] = report.exit_code
    return out


def write(report: Report, folder: Path) -> tuple[Path, Path]:
    """`tearsheet.json` and `tearsheet.html` in `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    json_file, html_file = folder / "tearsheet.json", folder / "tearsheet.html"
    json_file.write_text(json.dumps(payload(report), indent=1), encoding="utf-8")
    html_file.write_text(render(report), encoding="utf-8")
    return json_file, html_file
