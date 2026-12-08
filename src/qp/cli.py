"""Command-line entry point (`qp`). More commands are added by ticket P1-10."""

import logging
import os
from datetime import datetime
from pathlib import Path

import typer

from pipelines import notify
from pipelines.daily import RunContext, max_pending_sessions, run_daily
from pipelines.steps import default_steps
from qp import __version__
from qp.data.calendar import IST, CalendarError, NseCalendar

app = typer.Typer(help="Quant platform command-line tool.", no_args_is_help=True)
run_app = typer.Typer(help="Scheduled jobs.", no_args_is_help=True)
app.add_typer(run_app, name="run")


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
