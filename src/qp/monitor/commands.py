"""The `status`, `kill`, `report daily` and `backtest` commands (ticket P1-10).

`register` adds them to the `qp` app, so `qp.cli` stays a thin entry point."""

import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from pipelines import notify
from pipelines.daily import max_pending_sessions
from pipelines.steps import allowed_etfs
from qp import __version__
from qp.monitor import status as monitor
from qp.risk.killswitch import KillSwitch, KillSwitchError

# The trial ledger of P1-04. Until it is here a backtest cannot be logged (CLAUDE.md rule 4).
LEDGER_MODULE = Path(__file__).parents[1] / "validation" / "ledger.py"


def _now() -> datetime:
    return datetime.now().astimezone()


def _echo(text: str, *, err: bool = False) -> None:
    """ASCII only: the Windows console (cp1252) cannot print every character."""
    typer.echo(text.encode("ascii", "replace").decode(), err=err)


def _data_dir() -> Path:
    """`QP_DATA_DIR`, which must already exist: a mistyped one would look like a new, empty
    platform, and a halt written there would stop nothing."""
    setting = os.environ.get("QP_DATA_DIR")
    if not setting:
        _echo("FAILED: QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    if not Path(setting).is_dir():
        _echo(f"FAILED: QP_DATA_DIR {setting} does not exist", err=True)
        raise typer.Exit(1)
    return Path(setting)


def _collect(data_dir: Path, now: datetime) -> monitor.Snapshot:
    try:
        return monitor.collect(
            data_dir, now=now, etfs=allowed_etfs(), max_pending=max_pending_sessions()
        )
    except (OSError, KeyError, ValueError) as error:
        _echo(f"FAILED: the state cannot be read, treat as halted: {error}", err=True)
        raise typer.Exit(1) from error


def status() -> None:
    """Kill switch, last daily run and close verification. Exit 0 no problem found, 1 a problem
    or something unknown, 2 halted."""
    snapshot = _collect(_data_dir(), _now())
    _echo(f"qp {__version__}")
    for line in monitor.status_lines(snapshot):
        _echo(line)
    raise typer.Exit(snapshot.exit_code)


def daily_report(
    out: Annotated[
        Path | None, typer.Option("--out", help="Also write the report to this Markdown file.")
    ] = None,
) -> None:
    """The daily report in Markdown. Exit codes as for `qp status`."""
    now = _now()
    snapshot = _collect(_data_dir(), now)
    text = monitor.report_markdown(snapshot, now)
    _echo(text)
    if out is not None:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        except OSError as error:
            _echo(f"FAILED: cannot write {out}: {error}", err=True)
            raise typer.Exit(1) from error
    raise typer.Exit(snapshot.exit_code)


def kill(
    reason: Annotated[str, typer.Option(help="Why; kept with the halt.")] = (
        "manual kill from the command line"
    ),
) -> None:
    """Halt trading now (manual trigger of the kill switch). The halt stays until a restart with a
    named human, a post-mortem and a paper pass; no command clears it. It does not cancel or sell
    anything."""
    switch = KillSwitch(_data_dir())
    try:
        state = switch.trip("manual", reason, now=_now())
    except (KillSwitchError, OSError) as error:
        _echo(f"FAILED: {error}", err=True)
        _echo("Stop trading by hand: cancel orders and GTT stops at the broker.", err=True)
        raise typer.Exit(1) from error
    if not state.halted:
        _echo("FAILED: the switch does not read as halted. DO NOT TRADE.", err=True)
        raise typer.Exit(1)
    message = f"HALTED: {state.reason} (halt id {state.halt_id})"
    _echo(message)
    _echo(
        "Nothing was cancelled or sold: this command only records the halt. Cancel open orders "
        "and GTT stops, and decide on holdings, at the broker."
    )
    load_dotenv()  # for the Telegram settings; values are never printed
    try:
        notify.telegram(f"qp kill. {message}")
    except notify.NotifyError as error:
        _echo(f"the halt is saved, but no alert was sent: {error}", err=True)


def register(app: typer.Typer, validate: Callable[..., None]) -> None:
    """Add the commands to `app`. `validate` is the harness command `backtest` runs."""
    app.command()(status)
    app.command()(kill)
    report_app = typer.Typer(help="Reports.", no_args_is_help=True)
    report_app.command("daily")(daily_report)
    app.add_typer(report_app, name="report")

    @app.command()
    def backtest(
        strategy: Annotated[str, typer.Argument(help="Strategy name in config/strategies.yaml.")],
        capital: Annotated[
            int, typer.Option(help="Starting rupees (default: capital.max_live_capital_inr).")
        ] = 0,
        out: Annotated[str, typer.Option(help="Folder for the tear sheet.")] = "",
    ) -> None:
        """Walk-forward backtest with costs and tax: the same logged run as `qp validate`."""
        if not LEDGER_MODULE.is_file():
            _echo(
                "REFUSED: this version has no trial ledger (P1-04), and a backtest that is not "
                "logged is not allowed (CLAUDE.md rule 4).",
                err=True,
            )
            raise typer.Exit(1)
        validate(strategy, capital, out)
