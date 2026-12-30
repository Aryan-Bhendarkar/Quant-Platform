"""P1-04: the append-only trial ledger, the MLflow run and `qp validate` writing both."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from qp.coverage import Coverage, SurvivorOnlyError
from qp.validation import backtest as bt
from qp.validation import ledger, tearsheet, trials
from qp.validation.validate import validate
from tests.test_validation_harness import make_data, make_momentum, tri

REAL = Path(__file__).resolve().parents[1] / "docs" / "research" / "trial_ledger.csv"


def _log(folder: Path) -> trials.TrialLog:
    path = folder / "trial_ledger.csv"
    if not path.exists():
        ledger.create(path)
    return trials.TrialLog(path, folder / "ml runs", author="test")  # a space, as on the laptop


def _row(**over: object) -> dict[str, object]:
    return {**dict.fromkeys(ledger.COLUMNS, ""), "run_id": "a", "trials": 1, **over}


def _runs(log: trials.TrialLog) -> list[object]:
    return log.mlflow_runs()


# --- the file -------------------------------------------------------------------------------------


def test_the_committed_ledger_has_the_header_the_code_writes() -> None:
    assert REAL.read_bytes().split(b"\n")[0].decode() == ",".join(ledger.COLUMNS)
    ledger.read(REAL)


def test_a_test_cannot_write_the_real_ledger() -> None:
    before = REAL.read_bytes()
    with pytest.raises(ledger.LedgerError, match="test"):
        ledger.append(REAL, _row())
    assert REAL.read_bytes() == before


def test_under_pytest_the_default_ledger_is_not_the_real_one() -> None:
    assert ledger.default_path().resolve() != REAL.resolve()


def test_append_keeps_every_earlier_byte(tmp_path: Path) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    before = path.read_bytes()
    for number in range(5):
        ledger.append(path, _row(run_id=str(number), notes='two\nlines, "quoted"'))
        after = path.read_bytes()
        assert after.startswith(before)
        assert after[len(before) :].count(b"\n") == 1
        before = after
    assert [r["run_id"] for r in ledger.read(path)] == ["0", "1", "2", "3", "4"]
    assert ledger.read(path)[0]["notes"] == 'two lines, "quoted"'


@pytest.mark.parametrize(
    "damage",
    [
        lambda b: b[:-5],  # cut mid-row
        lambda b: b + b"half,a,row\n",
        lambda b: b.replace(b"run_id", b"id"),
        lambda b: b.replace(b",1,", b",-3,"),
    ],
)
def test_a_damaged_ledger_is_refused_not_repaired(tmp_path: Path, damage: object) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    ledger.append(path, _row(trials=1, trial_sharpes_json="[]"))
    path.write_bytes(damage(path.read_bytes()))  # type: ignore[operator]
    broken = path.read_bytes()
    with pytest.raises(ledger.LedgerError):
        ledger.append(path, _row(run_id="b"))
    assert path.read_bytes() == broken


def test_a_missing_ledger_is_not_started_afresh(tmp_path: Path) -> None:
    with pytest.raises(ledger.LedgerError):
        ledger.append(tmp_path / "gone.csv", _row())
    assert not (tmp_path / "gone.csv").exists()


def test_create_never_overwrites(tmp_path: Path) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    ledger.append(path, _row())
    with pytest.raises(ledger.LedgerError):
        ledger.create(path)
    assert len(ledger.read(path)) == 1


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_write_that_fails_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    ledger.append(path, _row())
    before = path.read_bytes()

    def fail(*_: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(os, step, fail)
    with pytest.raises(OSError, match="disk"):
        ledger.append(path, _row(run_id="b"))
    assert path.read_bytes() == before


def _child(code: str, *args: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", code, *args])  # noqa: S603


def test_a_process_killed_while_writing_leaves_the_file_whole(tmp_path: Path) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    before = path.read_bytes()
    code = (
        "import os, sys; from pathlib import Path; from qp.validation import ledger\n"
        "os.replace = lambda *a: os._exit(9)\n"
        "row = {**dict.fromkeys(ledger.COLUMNS, ''), 'trials': 1}\n"
        "ledger.append(Path(sys.argv[1]), row)\n"
    )
    assert _child(code, str(path)).wait() == 9
    assert path.read_bytes() == before
    ledger.append(path, _row())  # the dead process holds no lock
    assert len(ledger.read(path)) == 1


def test_concurrent_writers_lose_nothing(tmp_path: Path) -> None:
    path = tmp_path / "l.csv"
    ledger.create(path)
    code = (
        "import sys; from pathlib import Path; from qp.validation import ledger\n"
        "for n in range(15):\n"
        "    row = {**dict.fromkeys(ledger.COLUMNS, ''), 'trials': 1}\n"
        "    ledger.append(Path(sys.argv[1]), {**row, 'run_id': f'{sys.argv[2]}-{n}'})\n"
    )
    children = [_child(code, str(path), str(i)) for i in range(3)]
    assert [c.wait() for c in children] == [0, 0, 0]
    ids = [r["run_id"] for r in ledger.read(path)]
    assert len(ids) == len(set(ids)) == 45


# --- validate writes it ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def data() -> bt.MarketData:
    return make_data()


def test_every_run_is_logged_with_its_trials_and_earlier_rows_stand(
    tmp_path: Path, data: bt.MarketData
) -> None:
    log = _log(tmp_path)
    first = validate(
        "index_trend_filter", data, coverage=Coverage.FULL, benchmark=tri(data), log=log
    )
    assert first.exit_code != 0  # a failing run is logged like any other
    before = log.ledger.read_bytes()
    second = validate(
        "index_trend_filter", data, coverage=Coverage.FULL, benchmark=tri(data), log=log
    )
    assert log.ledger.read_bytes().startswith(before)
    rows = ledger.read(log.ledger)
    ids = list(dict.fromkeys(r["run_id"] for r in rows))
    assert len(ids) == 2
    done = [r for r in rows if r["status"] == "completed"]
    assert [r["coverage"] for r in done] == ["full", "full"]
    assert done[0]["passed"] == "false"
    assert float(done[0]["sharpe_wf"]) == pytest.approx(first.data["metrics"].sharpe, abs=1e-6)
    # the base, four perturbations, and the same five again at the higher brokerage
    assert ledger.trials_in(rows) == 22
    assert second.data["deflated_sharpe"]["trials"] == 22
    assert first.data["deflated_sharpe"]["trials"] == 11
    assert float(done[1]["dsr"]) == pytest.approx(second.data["deflated_sharpe"]["dsr"], abs=1e-6)
    gate = next(g for g in second.gates if g.name == "deflated_sharpe")
    assert "22 trials" in gate.detail and gate.stressed is not None
    assert second.data["run_id"] == ids[1]
    assert 0 <= second.data["pbo"]["probability"] <= 1
    assert "deflated_sharpe" in tearsheet.render(second)

    runs = _runs(log)
    assert {r.info.run_id for r in runs} == set(ids)  # type: ignore[attr-defined]
    for run in runs:
        assert run.info.status == "FINISHED"  # type: ignore[attr-defined]
        assert run.data.tags["coverage"] == "full"  # type: ignore[attr-defined]
        assert run.data.tags["trials"] == "11"  # type: ignore[attr-defined]


@pytest.mark.parametrize("stamp", ["survivor_only", "", None])
def test_a_refused_run_writes_no_row_and_no_mlflow_run(
    tmp_path: Path, data: bt.MarketData, stamp: str | None
) -> None:
    log = _log(tmp_path)
    before = log.ledger.read_bytes()
    with pytest.raises(SurvivorOnlyError):
        validate("index_trend_filter", data, coverage=stamp, benchmark=None, log=log)  # type: ignore[arg-type]
    assert log.ledger.read_bytes() == before
    assert not log.tracking.exists()


def test_a_survivor_only_universe_table_writes_nothing_either(tmp_path: Path) -> None:
    import polars as pl  # noqa: PLC0415

    log = _log(tmp_path)
    good = make_momentum(300)
    assert good.universe is not None
    table = good.universe.with_columns(pl.lit("survivor_only").alias("coverage"))
    bad = bt.market_data(good.prices, good.features, good.sessions, universe=table)
    with pytest.raises(SurvivorOnlyError):
        validate("nifty200_momentum", bad, coverage=Coverage.FULL, benchmark=None, log=log)
    assert ledger.read(log.ledger) == [] and not log.tracking.exists()


def test_validate_cannot_be_called_without_a_log(data: bt.MarketData) -> None:
    with pytest.raises(TypeError):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None)  # type: ignore[call-arg]


def test_nothing_runs_if_the_ledger_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData
) -> None:
    log = trials.TrialLog(tmp_path / "gone.csv", tmp_path / "mlruns", author="test")

    def explode(*_: object) -> None:
        raise AssertionError("a return was computed")

    monkeypatch.setattr(bt, "_simulate", explode)
    with pytest.raises(ledger.LedgerError):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=log)


@pytest.mark.parametrize("fail_at", [1, 3])
def test_a_crash_during_the_runs_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData, fail_at: int
) -> None:
    log = _log(tmp_path)
    real, calls = bt._simulate, []

    def failing(*args: object, **kwargs: object) -> None:
        calls.append(1)
        if len(calls) == fail_at:
            raise KeyboardInterrupt
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(bt, "_simulate", failing)
    with pytest.raises(KeyboardInterrupt):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=log)
    rows = ledger.read(log.ledger)
    assert [r["status"] for r in rows] == ["started", "crashed"]
    assert ledger.trials_in(rows) == 6  # what it set out to run
    assert (rows[1]["sharpe_wf"] != "") == (fail_at > 1)
    assert [r.info.status for r in _runs(log)] == ["FAILED"]  # type: ignore[attr-defined]


def test_a_crash_after_the_results_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData
) -> None:
    log = _log(tmp_path)

    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("tear sheet broke")

    monkeypatch.setattr(tearsheet, "build", fail)
    with pytest.raises(RuntimeError):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=log)
    last = ledger.read(log.ledger)[-1]
    assert last["status"] == "crashed" and "tear sheet broke" in last["notes"]
    assert last["sharpe_wf"] and last["max_dd"]


def test_a_process_killed_outright_has_already_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData
) -> None:
    """The count is declared before the runs, so no `finally` is needed for it."""
    log = _log(tmp_path)
    seen: list[int] = []

    def look(*_: object, **__: object) -> None:
        seen.append(log.trial_count())
        raise SystemExit(9)

    monkeypatch.setattr(bt, "_simulate", look)
    with pytest.raises(SystemExit):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=log)
    assert seen == [6]


def test_runs_known_only_to_mlflow_still_count(tmp_path: Path) -> None:
    """Another worktree's run, or rows lost with an uncommitted ledger."""
    log = _log(tmp_path)
    log.start("x", {}, "full", trials=7).finish("completed")
    log.ledger.unlink()
    ledger.create(log.ledger)
    assert log.trial_count() == 7


def test_an_earlier_tear_sheet_is_counted_once(tmp_path: Path) -> None:
    log = _log(tmp_path)
    sheet = tmp_path / "old-run" / "tearsheet.json"
    sheet.parent.mkdir()
    sheet.write_text(
        '{"strategy": "index_trend_filter", "generated": "2026-12-28T06:03:49+00:00",'
        ' "coverage": "full", "metrics": {"sharpe": 0.35, "max_drawdown": 0.524},'
        ' "perturbation": [{"label": "a", "sharpe": 0.39}, {"label": "b", "sharpe": 0.33}],'
        ' "brokerage_stress": {"metrics": {"sharpe": 0.29}}}',
        encoding="utf-8",
    )
    log.record_prior(sheet)
    rows = ledger.read(log.ledger)
    assert ledger.trials_in(rows) == 6
    assert rows[0]["status"] == "backfill" and rows[0]["dsr"] == ""
    assert ledger.sharpes_in(rows) == [0.35, 0.39, 0.33, 0.29]
    with pytest.raises(ledger.LedgerError, match="already"):
        log.record_prior(sheet)
    assert log.trial_count() == 6


def test_a_run_outside_the_log_adds_trials_once_and_never_takes_any(tmp_path: Path) -> None:
    log = _log(tmp_path)
    log.record_unlogged("probe", "x", "full", trials=1, why="a probe")
    row = ledger.read(log.ledger)[0]
    assert row["sharpe_wf"] == "" and row["status"] == "backfill"
    for label, count in (("probe", 1), ("other", 0), ("other", -1)):
        with pytest.raises(ledger.LedgerError):
            log.record_unlogged(label, "x", "full", trials=count, why="again")
    assert log.trial_count() == 1


def test_the_tear_sheet_shows_both_dsrs_and_calls_the_floor_a_house_rule(
    tmp_path: Path, data: bt.MarketData
) -> None:
    report = validate(
        "index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=_log(tmp_path)
    )
    page = tearsheet.render(report)
    for words in ("cross_trial_variance", "floor_variance", "dsr_cross_trial_only", "house rule"):
        assert words in page


@pytest.mark.parametrize(("listed", "in_mlflow", "counted"), [(5, 10, 10), (10, 5, 10)])
def test_a_partly_listed_run_counts_the_larger_of_the_two(
    tmp_path: Path, listed: int, in_mlflow: int, counted: int
) -> None:
    log = _log(tmp_path)
    trial = log.start("x", {}, "full", trials=in_mlflow)
    log.ledger.unlink()
    ledger.create(log.ledger)
    for part in (listed - 2, 2):  # two rows for the one run
        ledger.append(log.ledger, _row(run_id=trial.run_id, trials=part))
    assert log.trial_count() == counted


@pytest.mark.parametrize(
    ("target", "damage"),
    [("run", "empty"), ("run", "gone"), ("experiment", "empty"), ("experiment", "gone")],
)
def test_a_damaged_mlflow_store_is_refused_not_undercounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bt.MarketData, target: str, damage: str
) -> None:
    log = _log(tmp_path)
    trial = log.start("x", {}, "full", trials=7)
    experiment = next(p for p in log.tracking.iterdir() if (p / trial.run_id).is_dir())
    meta = experiment / (trial.run_id if target == "run" else "") / "meta.yaml"
    meta.unlink() if damage == "gone" else meta.write_bytes(b"")
    with pytest.raises(ledger.LedgerError, match=r"meta\.yaml"):
        log.trial_count()
    before = log.ledger.read_bytes()

    def explode(*_: object) -> None:
        raise AssertionError("a return was computed")

    monkeypatch.setattr(bt, "_simulate", explode)
    with pytest.raises(ledger.LedgerError):
        validate("index_trend_filter", data, coverage=Coverage.FULL, benchmark=None, log=log)
    assert log.ledger.read_bytes() == before
