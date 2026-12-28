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
from qp.monitor.status import Snapshot, collect, report_markdown, status_lines
from qp.risk.killswitch import KillSwitch

# The trial ledger of P1-04. Until it is here a backtest cannot be logged (CLAUDE.md rule 4).
LEDGER_MODULE = Path(__file__).parents[1] / "validation" / "ledger.py"
# The data folder next to the repo, which scripts/windows/run_daily.ps1 prefers over QP_DATA_DIR.
SIBLING_DATA = Path(__file__).resolve().parents[3].parent / "qp-data"
BY_HAND = "Stop trading by hand: cancel open orders and GTT stops at the broker."


class DataDirError(Exception):
    """There is no data folder to act on."""


def _now() -> datetime:
    return datetime.now().astimezone()


def _echo(text: str, *, err: bool = False) -> None:
    """ASCII only: the Windows console (cp1252) cannot print every character."""
    typer.echo(text.encode("ascii", "replace").decode(), err=err)


def _data_dir() -> Path:
    """The folder the daily run uses (run_daily.ps1): the sibling `qp-data` if there is one, else
    `QP_DATA_DIR`, from the shell or `.env`. It must exist: a mistyped one would look like a new,
    empty platform, and a halt written there would stop nothing."""
    try:
        load_dotenv()  # the repo's .env, as `qp run daily` loads it; values are never printed
    except (OSError, ValueError) as error:
        _echo(f"WARNING: .env cannot be read: {type(error).__name__}", err=True)
    setting = os.environ.get("QP_DATA_DIR")
    if SIBLING_DATA.is_dir():
        if setting and Path(setting).resolve() != SIBLING_DATA.resolve():
            _echo(
                f"WARNING: QP_DATA_DIR {setting} ignored, as the daily run does; "
                f"using {SIBLING_DATA}",
                err=True,
            )
        return SIBLING_DATA
    if not setting:
        raise DataDirError("QP_DATA_DIR is not set")
    if not Path(setting).is_dir():
        raise DataDirError(f"QP_DATA_DIR {setting} does not exist")
    return Path(setting)


def _collect(now: datetime) -> tuple[Path, Snapshot]:
    try:
        data_dir = _data_dir()
        return data_dir, collect(
            data_dir, now=now, etfs=allowed_etfs(), max_pending=max_pending_sessions()
        )
    except DataDirError as error:
        _echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    except Exception as error:  # its message could hold figures: the type only
        why = type(error).__name__
        _echo(f"FAILED: the state cannot be read, treat as halted: {why}", err=True)
        raise typer.Exit(1) from error


def status() -> None:
    """Kill switch, last daily run and close verification. Exit 0 no problem found, 1 a problem
    or something unknown, 2 halted."""
    data_dir, snapshot = _collect(_now())
    _echo(f"qp {__version__}, data folder {data_dir}")
    for line in status_lines(snapshot):
        _echo(line)
    raise typer.Exit(snapshot.exit_code)


def daily_report(
    out: Annotated[
        Path | None, typer.Option("--out", help="Also write the report to this Markdown file.")
    ] = None,
) -> None:
    """The daily report in Markdown. Exit codes as for `qp status`."""
    now = _now()
    _, snapshot = _collect(now)
    text = report_markdown(snapshot, now)
    _echo(text)
    if out is not None:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        except OSError as error:
            _echo(f"FAILED: cannot write {out}: {error}", err=True)
            raise typer.Exit(1) from error
    raise typer.Exit(snapshot.exit_code)


def _alert(message: str) -> None:
    """Tell the owner. Nothing that goes wrong here changes what `kill` did."""
    try:
        notify.telegram(message)
    except Exception as error:
        # only our own message is safe to print: another one could carry the bot token
        why = str(error) if isinstance(error, notify.NotifyError) else type(error).__name__
        _echo(f"no alert was sent: {why}", err=True)


def kill(
    reason: Annotated[str, typer.Option(help="Why; kept with the halt.")] = (
        "manual kill from the command line"
    ),
) -> None:
    """Halt trading now (manual trigger of the kill switch). The halt stays until a restart with a
    named human, a post-mortem and a paper pass; no command clears it. It does not cancel or sell
    anything."""
    data_dir: Path | None = None
    try:
        data_dir = _data_dir()
        state = KillSwitch(data_dir).trip("manual", reason, now=_now())
        if not state.halted:
            raise RuntimeError("the switch does not read as halted")
    except Exception as error:  # every failure gets the same advice and an alert
        where = f" (folder {data_dir})" if data_dir else ""
        message = f"FAILED{where}: {error}. DO NOT TRADE."
        _echo(message, err=True)
        _echo(BY_HAND, err=True)
        _alert(f"qp kill {message} {BY_HAND}")
        raise typer.Exit(1) from error
    message = f"HALTED: {state.reason} (halt id {state.halt_id})"
    _echo(message)
    _echo(f"Folder halted: {data_dir}")
    _echo(
        "Nothing was cancelled or sold: this command only records the halt. Cancel open orders "
        "and GTT stops, and decide on holdings, at the broker."
    )
    _alert(f"qp kill. {message}")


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
