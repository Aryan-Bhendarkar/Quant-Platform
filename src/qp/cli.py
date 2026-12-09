"""Command-line entry point (`qp`). More commands are added by ticket P1-10."""

import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from dotenv import load_dotenv

from pipelines import notify
from pipelines.daily import RunContext, max_pending_sessions, run_daily
from pipelines.steps import default_steps, smartapi_broker
from qp import __version__
from qp.data import broker_jobs, smartapi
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


@data_app.command("broker")
def broker_data(
    symbols: Annotated[str, typer.Option(help="Comma-separated NSE symbols, e.g. NIFTYBEES,TCS.")],
    start: Annotated[datetime, typer.Option("--from", formats=["%Y-%m-%d"])],
    end: Annotated[datetime, typer.Option("--to", formats=["%Y-%m-%d"])],
) -> None:
    """Fetch SmartAPI daily candles into prices_broker and compare them with the bhavcopy."""
    load_dotenv()  # the repo's .env, if present; values are never printed
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    first, last = start.date(), end.date()
    completed = NseCalendar.load().last_completed_session(datetime.now(IST))
    if last > completed or first > last:
        typer.echo(f"FAILED: --to must be on or before {completed}, and after --from", err=True)
        raise typer.Exit(1)
    wanted = {s.strip().upper() for s in symbols.split(",") if s.strip()}
    days = {first + timedelta(days=n) for n in range((last - first).days + 1)}
    try:
        credentials = smartapi.Credentials.from_env()
        tokens = smartapi.download_scrip_master(Path(data_dir), datetime.now(IST).date())
        with smartapi.SmartApiClient(credentials) as api:
            frame, unknown = smartapi.fetch_sessions(api, tokens, wanted, days)
    except smartapi.SmartApiError as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    added = smartapi.store_broker_prices(frame, Path(data_dir))
    typer.echo(f"{frame.height} candles fetched, {added} rows added")
    if unknown:
        typer.echo(f"not in the scrip master: {', '.join(unknown)}", err=True)
    report = smartapi.cross_check(Path(data_dir)).filter(
        pl.col("symbol").is_in(list(wanted)) & pl.col("date").is_between(first, last)
    )
    with pl.Config(tbl_rows=-1, tbl_hide_dataframe_shape=True):
        typer.echo(report if report.height else "no bhavcopy rows to compare in that range")
    if unknown:
        raise typer.Exit(1)


@data_app.command("backfill")
def backfill_data(
    start: Annotated[datetime, typer.Option("--from", formats=["%Y-%m-%d"])] = datetime(  # noqa: DTZ001
        2005, 1, 1
    ),
    symbols: Annotated[
        str, typer.Option(help="Comma-separated NSE symbols; default: every NSE -EQ symbol.")
    ] = "",
) -> None:
    """Fetch SmartAPI daily history into prices_broker. Safe to stop and re-run (resumes)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv()  # the repo's settings file, if present; values are never printed
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    end = NseCalendar.load().last_completed_session(datetime.now(IST))
    try:
        credentials = smartapi.Credentials.from_env()
        tokens = smartapi.download_scrip_master(Path(data_dir), datetime.now(IST).date())
        wanted = [s.strip().upper() for s in symbols.split(",") if s.strip()] or sorted(tokens)
        with smartapi.SmartApiClient(credentials) as api:
            report = broker_jobs.backfill(
                Path(data_dir), api, tokens, wanted, start=start.date(), end=end
            )
    except smartapi.SmartApiError as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"{report.requests} requests, {report.rows_added} rows added, {start:%Y-%m-%d} to {end}"
    )
    if report.unknown:
        typer.echo(f"not in the scrip master: {', '.join(report.unknown)}", err=True)
        raise typer.Exit(1)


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
    load_dotenv()  # the repo's settings file when run by hand; the scheduler wrapper sets them too
    now = datetime.now(IST)
    try:
        calendar = NseCalendar.load()
        latest = calendar.last_completed_session(now)
    except CalendarError as error:
        typer.echo(f"failed: {error}", err=True)
        try:
            notify.telegram(f"qp daily run: failed. {error}")
        except notify.NotifyError as send_error:
            typer.echo(str(send_error), err=True)
        raise typer.Exit(1) from error
    context = RunContext(
        data_dir=Path(data_dir),
        now=now,
        calendar=calendar,
        steps=default_steps(
            Path(data_dir),
            sessions_through=lambda day: [day, *calendar.sessions_between(day, latest)],
            broker=smartapi_broker(Path(data_dir)),
        ),
        max_pending=max_pending_sessions(),
        notify=notify.telegram,
        catch_up_all=catch_up_all,
    )
    outcome = run_daily(context)
    typer.echo(f"{outcome.status}: {outcome.detail}")
    raise typer.Exit(outcome.exit_code)


if __name__ == "__main__":
    app()
