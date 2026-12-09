"""Command-line entry point (`qp`). More commands are added by ticket P1-10."""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from pipelines import notify
from pipelines.daily import RunContext, max_pending_sessions, run_daily
from pipelines.steps import default_steps
from qp import __version__
from qp.data.bhavcopy import BhavcopyError
from qp.data.calendar import IST, CalendarError, NseCalendar
from qp.data.store import ConflictError, import_file
from qp.data.update import MissingDataError, update_day

app = typer.Typer(help="Quant platform command-line tool.", no_args_is_help=True)
run_app = typer.Typer(help="Scheduled jobs.", no_args_is_help=True)
app.add_typer(run_app, name="run")
data_app = typer.Typer(help="Market data.", no_args_is_help=True)
app.add_typer(data_app, name="data")


@data_app.command("import")
def import_data(
    path: Annotated[
        Path, typer.Argument(exists=True, help="A bhavcopy file, or a folder of them.")
    ],
) -> None:
    """Import downloaded NSE bhavcopy files into prices_daily."""
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    files = sorted(p for p in path.iterdir() if p.is_file()) if path.is_dir() else [path]
    failed = 0
    for file in files:
        try:
            added = import_file(file, Path(data_dir))
        except (BhavcopyError, ConflictError, OSError) as error:
            failed += 1
            typer.echo(f"{file.name}: FAILED: {error}", err=True)
        else:
            typer.echo(f"{file.name}: {added} rows added" if added else f"{file.name}: unchanged")
    if failed or not files:
        raise typer.Exit(1)


@data_app.command("update")
def update_data(
    day: Annotated[
        datetime, typer.Option("--date", formats=["%Y-%m-%d"], help="Session date, YYYY-MM-DD.")
    ],
) -> None:
    """Import one session's bhavcopy from the inbox folder."""
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    try:
        added = update_day(Path(data_dir), day.date())
    except (MissingDataError, BhavcopyError, ConflictError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{day:%Y-%m-%d}: {added} rows added" if added else f"{day:%Y-%m-%d}: unchanged")


@app.callback()
def main() -> None:
    """Quant platform command-line tool."""


@app.command()
def status() -> None:
    """Print the installed version (placeholder until P1-10)."""
    typer.echo(f"qp {__version__}")


@run_app.command()
def daily(
    catch_up_all: bool = typer.Option(
        False, "--catch-up-all", help="Process the backlog even above the catch-up limit."
    ),
) -> None:
    """Process every pending trading session, then exit."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    try:
        calendar = NseCalendar.load()
    except CalendarError as error:
        typer.echo(f"failed: {error}", err=True)
        try:
            notify.telegram(f"qp daily run: failed. {error}")
        except notify.NotifyError as send_error:
            typer.echo(str(send_error), err=True)
        raise typer.Exit(1) from error
    context = RunContext(
        data_dir=Path(data_dir),
        now=datetime.now(IST),
        calendar=calendar,
        steps=default_steps(Path(data_dir)),
        max_pending=max_pending_sessions(),
        notify=notify.telegram,
        catch_up_all=catch_up_all,
    )
    outcome = run_daily(context)
    typer.echo(f"{outcome.status}: {outcome.detail}")
    raise typer.Exit(outcome.exit_code)


if __name__ == "__main__":
    app()
