"""PROTECTED. Every attempt is an MLflow run and ledger rows (CLAUDE.md rule 4, ticket P1-04).

A run declares how many backtests it is about to make, in a `started` row, before making them, so a
process that is killed outright has still been counted. It ends with a `completed` or `crashed` row
that carries the results and declares no further trials.

The trial count is the ledger's, plus any run the MLflow store knows and the ledger does not (made
in another checkout, or rows lost with an uncommitted file). It is never lowered.

MLflow 3.18 keeps its file store (the stack's choice, ADR 0025) only with
`MLFLOW_ALLOW_FILE_STORE`; telemetry is switched off, as the harness makes no network requests.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from qp.validation import ledger

Check = Callable[[list[dict[str, str]]], None]  # refuses a row by raising, under the ledger lock
EXPERIMENT = "qp-validate"
AUTHOR_ENV = "QP_AUTHOR"
_RUN_ID = re.compile(r"[0-9a-f]{32}$")
_SOURCE = Path(__file__).resolve().parents[1]  # src/qp
_CONFIG = Path(__file__).resolve().parents[3] / "config"


def code_version() -> str:
    """A fingerprint of the code and the config that produced a result."""
    digest = hashlib.sha256()
    for root, pattern in ((_SOURCE, "*.py"), (_CONFIG, "*.yaml")):
        for path in sorted(root.rglob(pattern), key=lambda p: p.relative_to(root).as_posix()):
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:12]


def _client(tracking: Path) -> Any:
    os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    os.environ["DO_NOT_TRACK"] = "true"
    try:
        from mlflow.tracking import MlflowClient  # noqa: PLC0415 (slow, and only needed here)
    except ImportError as error:
        raise ledger.LedgerError(
            f"MLflow is not installed ({error}); run `uv sync --all-groups`"
        ) from error
    return MlflowClient(tracking_uri=tracking.resolve().as_uri())


def _check_store(tracking: Path) -> None:
    """Every experiment and run folder has a readable `meta.yaml`."""
    experiments = [p for p in tracking.iterdir() if p.is_dir() and p.name.isdigit()]
    runs = [p for e in experiments for p in e.iterdir() if p.is_dir() and _RUN_ID.match(p.name)]
    for folder in (*experiments, *runs):
        meta = folder / "meta.yaml"
        try:
            readable = isinstance(yaml.safe_load(meta.read_text(encoding="utf-8")), dict)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            readable = False
        if not readable:
            raise ledger.LedgerError(f"{meta}: missing or unreadable; restore it before any trial")


def _experiment(client: Any) -> str:
    found = client.get_experiment_by_name(EXPERIMENT)
    return str(found.experiment_id if found else client.create_experiment(EXPERIMENT))


@dataclass
class TrialLog:
    """Where trials are recorded: the ledger file and the MLflow store's folder."""

    ledger: Path
    tracking: Path
    author: str = field(default_factory=lambda: os.environ.get(AUTHOR_ENV) or getpass.getuser())

    def mlflow_runs(self) -> list[Any]:
        """Every run of the experiment. A store that does not read cleanly raises `LedgerError`:
        MLflow skips what it cannot read, which would lower the count."""
        if not self.tracking.exists():
            return []
        _check_store(self.tracking)
        try:
            return self._search()
        except Exception as error:  # MLflow raises many kinds on a damaged store
            raise ledger.LedgerError(
                f"{self.tracking}: MLflow cannot read it ({error!r})"
            ) from error

    def _search(self) -> list[Any]:
        client = _client(self.tracking)
        found = client.get_experiment_by_name(EXPERIMENT)
        if found is None:
            return []
        runs: list[Any] = []
        token = None
        while True:
            page = client.search_runs([found.experiment_id], page_token=token)
            runs += list(page)
            token = page.token
            if not token:
                return runs

    def _counts(self, rows: list[dict[str, str]]) -> dict[str, int]:
        """Trials by run: the larger of what the ledger rows and MLflow say."""
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["run_id"]] = counts.get(row["run_id"], 0) + int(row["trials"])
        for run in self.mlflow_runs():
            run_id = run.info.run_id
            tag = run.data.tags.get("trials")
            found = int(tag) if tag is not None else int(run_id not in counts)
            counts[run_id] = max(counts.get(run_id, 0), found)
        return counts

    def _unlisted(self, rows: list[dict[str, str]]) -> list[Any]:
        listed = {row["run_id"] for row in rows}
        return [run for run in self.mlflow_runs() if run.info.run_id not in listed]

    def trial_count(self) -> int:
        return sum(self._counts(ledger.read(self.ledger)).values())

    def trial_sharpes(self) -> list[float]:
        rows = ledger.read(self.ledger)
        out = ledger.sharpes_in(rows)
        for run in self._unlisted(rows):
            out += json.loads(run.data.tags.get("trial_sharpes", "[]"))
        return out

    def start(
        self,
        strategy: str,
        params: Mapping[str, Any],
        coverage: str,
        *,
        trials: int,
        status: str = "started",
        check: Check | None = None,
    ) -> Trial:
        """Refuses (`LedgerError`) before anything is computed if either record cannot be made."""
        self.trial_count()  # both records read cleanly, or nothing is run
        client = _client(self.tracking)
        version = code_version()
        run = client.create_run(
            _experiment(client),
            run_name=strategy,
            tags={"coverage": coverage, "strategy": strategy, "strategy_version": version},
        )
        for name, value in params.items():
            client.log_param(run.info.run_id, name, value)
        trial = Trial(self, client, run.info.run_id, strategy, version, dict(params), coverage)
        trial.declare(trials, status, check)
        return trial

    def record_prior(self, tearsheet_file: Path, label: str = "") -> None:
        """Count a run made before the ledger existed, from its tear sheet. Trials: the base and
        each perturbation, twice if the brokerage rerun was made."""
        sheet = json.loads(tearsheet_file.read_text(encoding="utf-8"))
        sharpes = [sheet["metrics"]["sharpe"], *(v["sharpe"] for v in sheet["perturbation"])]
        stress = sheet.get("brokerage_stress")
        count = len(sharpes) * (2 if stress else 1)
        if stress:
            sharpes.append(stress["metrics"]["sharpe"])
        self.record_unlogged(
            label or f"prior-{tearsheet_file.parent.name}",
            sheet["strategy"],
            sheet["coverage"],
            trials=count,
            why="run before the ledger existed, entered from its tear sheet",
            sharpes=sharpes,
            max_dd=sheet["metrics"]["max_drawdown"],
            when=sheet["generated"],
            sheet=sheet,
        )

    def record_unlogged(
        self,
        label: str,
        strategy: str,
        coverage: str,
        *,
        trials: int,
        why: str,
        sharpes: Sequence[float] = (),
        max_dd: float | None = None,
        when: str = "",
        sheet: Mapping[str, Any] | None = None,
    ) -> None:
        """Count backtests that were made outside this log, once per `label`. The first of
        `sharpes` is the base run's; none are given if none were kept."""
        if trials < 1:
            raise ledger.LedgerError(f"{label}: a record adds trials, never takes them away")
        if any(row["notes"].startswith(f"{label}:") for row in ledger.read(self.ledger)):
            raise ledger.LedgerError(f"{label} is already in the ledger")
        seen = json.dumps(list(sharpes))
        client = _client(self.tracking)
        run = client.create_run(
            _experiment(client),
            run_name=label,
            tags={
                "coverage": coverage,
                "strategy": strategy,
                "trials": str(trials),
                "trial_sharpes": seen,
            },
        )
        if sheet is not None:
            client.log_dict(run.info.run_id, dict(sheet), "tearsheet.json")
        client.set_terminated(run.info.run_id)
        row = {
            "run_id": run.info.run_id,
            "timestamp_utc": when or datetime.now(UTC).isoformat(timespec="seconds"),
            "strategy": strategy,
            "strategy_version": "unrecorded",
            "params_json": "{}",
            "author": self.author,
            "sharpe_wf": f"{sharpes[0]:.6f}" if sharpes else "",
            "dsr": "",
            "max_dd": "" if max_dd is None else f"{max_dd:.6f}",
            "passed": "false",
            "notes": f"{label}: {why}",
            "coverage": coverage,
            "status": "backfill",
            "trials": trials,
            "trial_sharpes_json": seen,
        }
        ledger.append(self.ledger, row)


@dataclass
class Trial:
    log: TrialLog
    client: Any
    run_id: str
    strategy: str
    version: str
    params: dict[str, Any]
    coverage: str
    declared: int = 0
    sharpes: list[float] = field(default_factory=list)  # of every backtest made, annualised
    sharpe_wf: float | None = None  # of the base run
    max_dd: float | None = None

    def _row(self, status: str, trials: int, notes: str, **over: str) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "strategy": self.strategy,
            "strategy_version": self.version,
            "params_json": json.dumps(self.params, sort_keys=True, default=str),
            "author": self.log.author,
            "sharpe_wf": "",
            "dsr": "",
            "max_dd": "",
            "passed": "",
            "notes": notes,
            "coverage": self.coverage,
            "status": status,
            "trials": trials,
            "trial_sharpes_json": "[]",
            **over,
        }

    def declare(self, trials: int, status: str = "started", check: Check | None = None) -> None:
        """Count `trials` more backtests, before they are made."""
        self.declared += trials
        self.client.set_tag(self.run_id, "trials", str(self.declared))
        row = self._row(status, trials, "declared before running")
        ledger.append(self.log.ledger, row, check)

    def finish(
        self,
        status: str,
        *,
        dsr: float | None = None,
        passed: bool | None = None,
        notes: str = "",
        metrics: Mapping[str, float] | None = None,
        sheet: Mapping[str, Any] | None = None,
    ) -> None:
        def number(value: float | None) -> str:
            return "" if value is None else f"{value:.6f}"

        sharpes = json.dumps([round(v, 6) for v in self.sharpes])
        row = self._row(
            status,
            0,
            notes,
            sharpe_wf=number(self.sharpe_wf),
            dsr=number(dsr),
            max_dd=number(self.max_dd),
            passed="" if passed is None else str(passed).lower(),
            trial_sharpes_json=sharpes,
        )
        # the ledger first: it is the record the count is read from
        ledger.append(self.log.ledger, row)
        self.client.set_tag(self.run_id, "trial_sharpes", sharpes)
        self.client.set_tag(self.run_id, "status", status)
        found = {**(metrics or {}), "sharpe_wf": self.sharpe_wf, "max_drawdown": self.max_dd}
        for name, value in {**found, "dsr": dsr}.items():
            if value is not None:
                self.client.log_metric(self.run_id, name, value)
        if sheet is not None:
            self.client.log_dict(self.run_id, dict(sheet), "tearsheet.json")
        self.client.set_terminated(
            self.run_id, "FINISHED" if status.endswith("completed") else "FAILED"
        )
