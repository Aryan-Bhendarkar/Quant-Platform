"""`qp kill`, `qp status`, `qp report daily` and `qp backtest` (ticket P1-10).

Every test uses a temporary data folder; nothing reaches the network."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
import typer
from typer.testing import CliRunner

from pipelines import notify
from pipelines.state import State
from qp import cli
from qp.data import nse_mcp, nse_web
from qp.data.bhavcopy import SCHEMA
from qp.data.calendar import IST
from qp.data.store import write_year
from qp.monitor import commands
from qp.monitor.status import Snapshot
from qp.risk import killswitch
from qp.risk.killswitch import KillStatus, KillSwitch, KillSwitchError

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=IST)
SESSIONS = [date(2026, 12, day) for day in (17, 18, 21, 22, 23)]
LATEST = SESSIONS[-1]
REAL_SIBLING = commands.SIBLING_DATA


@pytest.fixture(autouse=True)
def _no_outside_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # without this a test run from a checkout would halt the real qp-data next to it
    monkeypatch.setattr(commands, "SIBLING_DATA", tmp_path / "no-sibling")
    monkeypatch.setattr(commands, "load_dotenv", lambda: None)
    monkeypatch.setattr(notify, "telegram", lambda _text: None)
    monkeypatch.setattr(commands, "_now", lambda: NOW)


def _run(data_dir: Path, *args: str, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    result = CliRunner().invoke(cli.app, list(args))
    return result.exit_code, result.output


def _prices(data_dir: Path, source: str = "nse_manual", days: list[date] = SESSIONS) -> None:
    symbols = ["NIFTYBEES", "LIQUIDBEES", "ABC"]
    rows = [(day, symbol) for day in days for symbol in symbols]
    frame = pl.DataFrame(
        {name: pl.Series(name, [None] * len(rows), dtype=t) for name, t in SCHEMA.items()}
    ).with_columns(
        pl.Series("date", [d for d, _ in rows], dtype=pl.Date),
        pl.Series("symbol", [s for _, s in rows]),
        pl.lit("EQ").alias("series"),
        pl.lit(100.0).alias("close"),
        pl.lit(1000, dtype=pl.Int64).alias("volume"),
        pl.lit(1e6).alias("turnover"),
        pl.lit(source).alias("source"),
    )
    write_year(data_dir, days[0].year, frame)


def _state(data_dir: Path, status: str = "success", through: date | None = LATEST) -> None:
    with State(data_dir / "state.duckdb") as state:
        state.start_run("r1", NOW - timedelta(minutes=5))
        if through is not None:
            state.complete_session("r1", through)
        state.finish_run("r1", NOW, status, "detail of the run")


def _start_switch(data_dir: Path) -> None:
    """Bring the switch to running the only way there is: trip, documents, restart."""
    switch = KillSwitch(data_dir)
    halt = switch.trip("manual", "first start", now=NOW - timedelta(days=2))
    assert halt.halt_id
    post_mortem = data_dir / "post_mortem.md"
    post_mortem.write_text(f"{halt.halt_id} manual", encoding="utf-8")
    paper_pass = data_dir / "paper_pass.json"
    record = {
        "result": "pass",
        "halt_id": halt.halt_id,
        "completed_at": (NOW - timedelta(days=1)).isoformat(),
        "triggers": ["manual"],
        "reconciled": True,
    }
    paper_pass.write_text(json.dumps(record), encoding="utf-8")
    switch.restart("Owner", post_mortem, paper_pass, now=NOW)


def _healthy(data_dir: Path) -> None:
    _prices(data_dir)
    _state(data_dir)
    _start_switch(data_dir)


def _report(data_dir: Path, session: date, status: str, **extra: Any) -> None:
    folder = data_dir / "checks" / "nse_mcp"
    folder.mkdir(parents=True, exist_ok=True)
    content = {"session": session.isoformat(), "status": status, **extra}
    (folder / f"{session.isoformat()}.json").write_text(json.dumps(content), encoding="utf-8")


def _files(data_dir: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in data_dir.rglob("*") if p.is_file()}


# -- help and errors ------------------------------------------------------------------------


def _commands(command: Any, path: list[str]) -> list[list[str]]:
    found = [path]
    for name, child in getattr(command, "commands", {}).items():
        found += _commands(child, [*path, name])
    return found


def test_every_command_has_help() -> None:
    every = _commands(typer.main.get_command(cli.app), [])
    names = {" ".join(path) for path in every}
    assert {"data update", "data check", "validate", "backtest"} <= names
    assert {"report daily", "kill", "status"} <= names
    for path in every:
        result = CliRunner().invoke(cli.app, [*path, "--help"])
        assert result.exit_code == 0, path
        assert "Usage" in result.output, path


@pytest.mark.parametrize("args", [["status"], ["report", "daily"], ["kill"]])
def test_no_data_dir_fails(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 1
    assert "QP_DATA_DIR is not set" in result.output


@pytest.mark.parametrize("args", [["status"], ["report", "daily"], ["kill"]])
def test_a_data_dir_that_does_not_exist_fails_and_is_not_made(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output = _run(tmp_path / "typo", *args, monkeypatch=monkeypatch)
    assert code == 1
    assert "does not exist" in output
    assert not (tmp_path / "typo").exists()


# -- kill -----------------------------------------------------------------------------------


def test_kill_halts_a_running_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _start_switch(tmp_path)
    assert not KillSwitch(tmp_path).status().halted
    alerts: list[str] = []
    monkeypatch.setattr(notify, "telegram", alerts.append)
    code, output = _run(tmp_path, "kill", "--reason", "bad data", monkeypatch=monkeypatch)
    assert code == 0, output
    status = KillSwitch(tmp_path).status()
    assert status.halted and status.reason == "manual: bad data"
    assert str(status.halt_id) in output
    assert "Nothing was cancelled or sold" in output
    assert alerts and "bad data" in alerts[0]


def test_kill_goes_through_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def observe(*_: object, **__: object) -> None:
        raise AssertionError("kill must not call observe")

    monkeypatch.setattr(KillSwitch, "observe", observe)
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 0, output
    assert KillSwitch(tmp_path).status().halted


def test_kill_that_cannot_save_the_halt_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise KillSwitchError("DO NOT TRADE: the halt could not be saved")

    monkeypatch.setattr(killswitch.KillSwitch, "trip", refuse)
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 1
    assert "DO NOT TRADE" in output
    assert "HALTED:" not in output


def test_kill_stands_when_the_alert_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_text: str) -> None:
        raise notify.NotifyError("Telegram send failed (URLError)")

    monkeypatch.setattr(notify, "telegram", fail)
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 0
    assert "Telegram send failed" in output
    assert KillSwitch(tmp_path).status().halted


def test_kill_prints_on_a_cp1252_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, output = _run(tmp_path, "kill", "--reason", "price \u2192 0", monkeypatch=monkeypatch)
    assert code == 0
    assert output.isascii()


# -- status and report ----------------------------------------------------------------------

BOTH = [["status"], ["report", "daily"]]


@pytest.mark.parametrize("args", BOTH)
def test_healthy_folder_exits_zero_and_writes_nothing(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    before = _files(tmp_path)
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 0, output
    assert "Kill switch: not halted" in output
    assert "3 of 3 closes verified" in output
    # positions and orders do not exist yet: never printed as zeros
    assert "Positions, orders, P&L and signals: not available" in output
    assert _files(tmp_path) == before


@pytest.mark.parametrize("args", BOTH)
def test_an_empty_folder_is_never_reported_as_fine(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 2, output  # no kill switch state is HALTED
    assert "HALTED (no kill switch state)" in output
    assert "no daily run is recorded" in output
    assert "no verdict problems" not in output
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("break_it", "says"),
    [
        (lambda d: (d / "state.duckdb").write_bytes(b"junk"), "run record cannot be read"),
        (lambda d: (d / "state.duckdb").unlink(), "no daily run is recorded"),
        (
            lambda d: (d / "prices_daily" / "year=2026" / "prices.parquet").write_bytes(b"junk"),
            "cannot be checked",
        ),
    ],
)
def test_unreadable_or_missing_state_fails(
    break_it: Any, says: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    break_it(tmp_path)
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert says in output


def test_a_corrupt_kill_switch_state_is_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    (tmp_path / "kill_switch.json").write_text("{", encoding="utf-8")
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 2
    assert "HALTED (kill switch state is unreadable)" in output


@pytest.mark.parametrize("status", ["failed", "halted", "running"])
def test_a_last_run_that_did_not_succeed_fails(
    status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prices(tmp_path)
    _state(tmp_path, status=status)
    _start_switch(tmp_path)
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert f"last daily run: {status}" in output


def test_pending_sessions_are_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prices(tmp_path)
    _state(tmp_path, through=SESSIONS[-3])
    _start_switch(tmp_path)
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert "2 session(s) pending" in output


@pytest.mark.parametrize("args", BOTH)
def test_partly_verified_sessions_are_said_and_do_not_fail(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    _report(tmp_path, SESSIONS[-2], "incomplete", lag_only=True, checked=30, in_scope=250)
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 0, output
    assert f"{SESSIONS[-2]}: only partly verified (30 of 250 confirmed)" in output


@pytest.mark.parametrize("args", BOTH)
def test_a_suspect_session_fails_however_old(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    old = date(2026, 11, 2)
    _report(tmp_path, old, "suspect", mismatches={"ABC": [100, 101]})
    _report(tmp_path, SESSIONS[-2], "suspect", mismatches={"ABC": [100, 101]})
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1, output
    assert f"{old}: SUSPECT" in output
    assert f"{SESSIONS[-2]}: SUSPECT" in output
    assert "0 of 3 closes verified" in output


def test_an_unreadable_check_report_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _healthy(tmp_path)
    folder = tmp_path / "checks" / "nse_mcp"
    folder.mkdir(parents=True)
    (folder / f"{LATEST}.json").write_text("{", encoding="utf-8")
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert f"{LATEST}: the check report cannot be read" in output


@pytest.mark.parametrize("args", BOTH)
def test_unverified_closes_are_marked(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prices(tmp_path, source="tejhq")  # neither official nor confirmed against NSE
    _state(tmp_path)
    _start_switch(tmp_path)
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1, output
    assert "UNVERIFIED" in output
    assert "0 of 3 closes verified" in output


def test_report_can_be_written_to_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    _healthy(data)
    out = tmp_path / "reports" / "daily.md"
    code, output = _run(data, "report", "daily", "--out", str(out), monkeypatch=monkeypatch)
    assert code == 0, output
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# qp daily report")
    # text written by others is never repeated; the report says where to read it
    assert "detail of the run" not in text
    assert "logs/daily-2026-12-23.log" in text


def test_an_unknown_calendar_year_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _healthy(tmp_path)
    monkeypatch.setattr(commands, "_now", lambda: datetime(2050, 1, 3, 20, tzinfo=UTC))
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert "trading calendar" in output


# -- backtest -------------------------------------------------------------------------------


def test_backtest_refuses_without_the_trial_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(commands, "LEDGER_MODULE", tmp_path / "absent.py")
    code, output = _run(tmp_path, "backtest", "index_trend_filter", monkeypatch=monkeypatch)
    assert code == 1
    assert "REFUSED" in output and "trial ledger" in output


def test_backtest_runs_the_validation_harness_once_runs_are_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "ledger.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(commands, "LEDGER_MODULE", tmp_path / "ledger.py")
    code, output = _run(tmp_path, "backtest", "no_such_strategy", monkeypatch=monkeypatch)
    assert code == 1
    assert "unknown strategy" in output  # from `validate` itself


# -- the data folder, as the daily run finds it ---------------------------------------------


def test_the_sibling_folder_is_the_one_run_daily_uses() -> None:
    assert Path(__file__).resolve().parents[1].parent / "qp-data" == REAL_SIBLING


def test_kill_from_a_fresh_shell_reads_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    monkeypatch.setattr(
        commands, "load_dotenv", lambda: monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    )
    result = CliRunner().invoke(cli.app, ["kill"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "kill_switch.json").is_file()
    assert f"Folder halted: {tmp_path}" in result.output


@pytest.mark.parametrize("setting", ["stale", None])
def test_kill_prefers_the_sibling_folder_as_run_daily_does(
    setting: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sibling, stale = tmp_path / "qp-data", tmp_path / "stale"
    sibling.mkdir()
    stale.mkdir()
    monkeypatch.setattr(commands, "SIBLING_DATA", sibling)
    if setting:
        monkeypatch.setenv("QP_DATA_DIR", str(stale))
    else:
        monkeypatch.delenv("QP_DATA_DIR", raising=False)
    result = CliRunner().invoke(cli.app, ["kill"])
    assert result.exit_code == 0, result.output
    assert KillSwitch(sibling).status().reason.startswith("manual")
    assert list(stale.iterdir()) == []
    assert f"Folder halted: {sibling}" in result.output
    assert ("ignored" in result.output) == bool(setting)


# -- kill: every failure --------------------------------------------------------------------

BY_HAND = "Stop trading by hand"


def _raise(error: Exception) -> Any:
    def fail(*_: object, **__: object) -> None:
        raise error

    return fail


@pytest.mark.parametrize(
    "error",
    [KillSwitchError("could not be saved"), OSError("disk"), RuntimeError("anything else")],
)
def test_a_halt_that_is_not_saved_says_so_and_alerts(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(notify, "telegram", alerts.append)
    monkeypatch.setattr(KillSwitch, "trip", _raise(error))
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 1
    assert str(error) in output and BY_HAND in output
    assert alerts and "FAILED" in alerts[0]


@pytest.mark.parametrize("folder", ["", "typo"])
def test_kill_without_a_data_folder_says_to_stop_by_hand(
    folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(notify, "telegram", alerts.append)
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path / folder) if folder else "")
    result = CliRunner().invoke(cli.app, ["kill"])
    assert result.exit_code == 1
    assert BY_HAND in result.output
    assert alerts


def test_kill_fails_if_the_switch_does_not_read_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KillSwitch, "trip", lambda *_, **__: KillStatus(False, ""))
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 1
    assert "DO NOT TRADE" in output and BY_HAND in output
    assert "HALTED:" not in output


def test_kill_stands_when_the_alert_raises_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notify, "telegram", _raise(RuntimeError("bot123:secret")))
    code, output = _run(tmp_path, "kill", monkeypatch=monkeypatch)
    assert code == 0, output
    assert "no alert was sent: RuntimeError" in output
    assert "secret" not in output


# -- status: what must be a problem ---------------------------------------------------------


@pytest.mark.parametrize("args", BOTH)
def test_an_old_unreadable_check_report_fails(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    folder = tmp_path / "checks" / "nse_mcp"
    folder.mkdir(parents=True)
    (folder / "2026-11-02.json").write_text("{", encoding="utf-8")
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1, output
    assert "2026-11-02: the check report cannot be read" in output


@pytest.mark.parametrize("name", ["NSE", "NSE MCP"])
@pytest.mark.parametrize("args", BOTH)
def test_an_nse_block_is_shown_and_fails(
    args: list[str], name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    module = nse_web if name == "NSE" else nse_mcp
    monkeypatch.setattr(module, "block_reason", lambda _data_dir: "refused with 403")
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1, output
    # once as a problem, once in its own section
    # once as a problem, once in its own section; the refusal's own words are not repeated
    assert output.count(f"{name} requests are blocked") == 2
    assert "refused with 403" not in output
    assert "none found" not in output


def test_a_processed_session_in_the_future_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prices(tmp_path)
    _state(tmp_path, through=date(2026, 12, 24))
    _start_switch(tmp_path)
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert "2026-12-24 is after the latest completed session" in output


def test_a_latest_check_report_that_failed_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    _report(tmp_path, SESSIONS[-2], "failed")
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert f"the latest NSE check ({SESSIONS[-2]}) failed" in output


def test_a_failed_check_step_is_not_hidden_by_a_later_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    with State(tmp_path / "state.duckdb") as state:
        state.record_step("r1", SESSIONS[-2], "nse_check", "failed", "not passed for 3 sessions")
        state.start_run("r2", NOW + timedelta(minutes=1))
        state.finish_run("r2", NOW + timedelta(minutes=2), "nothing_pending", "up to date")
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1, output
    assert "the latest NSE check step failed" in output


def test_a_switch_that_cannot_be_read_is_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    monkeypatch.setattr(KillSwitch, "status", _raise(RuntimeError("boom")))
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 2, output
    assert "HALTED (its state cannot be read: RuntimeError)" in output
    assert "boom" not in output


# -- no text written elsewhere is repeated (it can hold prices) ------------------------------

LEAKS = [
    'BhavcopyError: unreadable value (conversion failed ["4,321"])',
    "RuntimeError: differ (stored, NSE): {'ABC': {'close': (4321, 4400)}, 'DEF': 4,321}",
    "ComputeError 4321",
]


@pytest.mark.parametrize("said", LEAKS)
@pytest.mark.parametrize("args", BOTH)
def test_run_and_step_details_are_not_repeated(
    args: list[str], said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    with State(tmp_path / "state.duckdb") as state:
        state.start_run("r2", NOW + timedelta(minutes=1))
        state.record_step("r2", LATEST, "market_data", "failed", said)
        state.finish_run("r2", NOW + timedelta(minutes=2), "failed", f"{LATEST}: {said}")
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1, output
    assert "4321" not in output and "4,321" not in output and "4400" not in output
    error = said.split(":", maxsplit=1)[0]
    shown = f" ({error})" if error.endswith("Error") else ""
    assert f"{LATEST} market_data: failed{shown}" in output
    assert "logs/daily-2026-12-23.log" in output


@pytest.mark.parametrize("args", BOTH)
def test_the_reason_of_a_halt_is_not_repeated(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    KillSwitch(tmp_path).trip("manual", "NIFTYBEES fell to 4,321", now=NOW)
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 2, output
    assert "HALTED (manual" in output and "kill_switch.json" in output
    assert "4,321" not in output


@pytest.mark.parametrize(
    ("name", "module", "clear"),
    [("NSE", nse_web, "qp data nse-clear"), ("NSE MCP", nse_mcp, "qp data nse-mcp-clear")],
)
def test_a_block_says_when_and_how_to_see_it(
    name: str, module: Any, clear: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    reason = "refused: price 4,321 at 2026-12-22T18:00:00+00:00; more"
    monkeypatch.setattr(module, "block_reason", lambda _data_dir: reason)
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1
    assert f"{name} requests are blocked since 2026-12-22T18:00:00+00:00" in output
    assert module.REFUSAL_STATE.as_posix() in output and clear in output
    assert "4,321" not in output


@pytest.mark.parametrize("args", BOTH)
def test_an_error_reading_closes_shows_its_type_only(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    monkeypatch.setattr(nse_mcp, "close_verification", _raise(ValueError('["4,321"]')))
    code, output = _run(tmp_path, *args, monkeypatch=monkeypatch)
    assert code == 1
    assert "closes cannot be checked (ValueError)" in output
    assert "4,321" not in output


def test_an_unexpected_error_shows_its_type_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _healthy(tmp_path)
    monkeypatch.setattr(nse_mcp, "read_status", _raise(TypeError("4,321")))
    (tmp_path / "checks" / "nse_mcp").mkdir(parents=True)
    (tmp_path / "checks" / "nse_mcp" / f"{LATEST}.json").write_text("{}", encoding="utf-8")
    code, output = _run(tmp_path, "status", monkeypatch=monkeypatch)
    assert code == 1
    assert "TypeError" in output and "4,321" not in output


def test_a_snapshot_is_halted_until_shown_otherwise() -> None:
    assert Snapshot().exit_code == 2
