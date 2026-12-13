"""Command-line entry point (`qp`). More commands are added by ticket P1-10."""

import logging
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import polars as pl
import typer
from dotenv import load_dotenv
from filelock import FileLock, Timeout

from pipelines import notify
from pipelines.daily import LOCK_NAME, RunContext, max_pending_sessions, run_daily
from pipelines.steps import default_steps, smartapi_broker
from qp import __version__
from qp.data import nse_circulars, nse_files, nse_web, smartapi, third_party
from qp.data.bhavcopy import BhavcopyError
from qp.data.calendar import IST, CalendarError, NseCalendar
from qp.data.nse_mcp import NseMcp
from qp.data.store import ConflictError, import_file
from qp.data.update import MissingDataError, update_day

app = typer.Typer(help="Quant platform command-line tool.", no_args_is_help=True)
run_app = typer.Typer(help="Scheduled jobs.", no_args_is_help=True)
app.add_typer(run_app, name="run")
data_app = typer.Typer(help="Market data.", no_args_is_help=True)
app.add_typer(data_app, name="data")
history_app = typer.Typer(help="Third-party bhavcopy history (ADR 0014).", no_args_is_help=True)
data_app.add_typer(history_app, name="history")
circulars_app = typer.Typer(
    help="NSE circular archive (ADR 0017, 4 requests a minute).", no_args_is_help=True
)
data_app.add_typer(circulars_app, name="circulars")


def _data_dir() -> Path:
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    return Path(data_dir)


@history_app.command("download")
def history_download() -> None:
    """Download TejHQ and NSEDATA4ME data files, pinned and hashed, into raw/third_party/.
    Data only: neither project's code is run."""
    data_dir = _data_dir()
    transport = third_party.UrllibTransport()
    try:
        for name, download in (
            (third_party.TEJHQ, third_party.download_tejhq),
            (third_party.NSEDATA4ME, third_party.download_nsedata4me),
        ):
            folder = download(data_dir, transport, now=datetime.now(UTC))
            typer.echo(f"{name}: {folder}")
    except (third_party.ThirdPartyError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error


@history_app.command("import")
def history_import() -> None:
    """Add the latest downloads to prices_daily and write a comparison report. Stored rows are
    never overwritten; differences are reported."""
    data_dir = _data_dir()
    now = datetime.now(UTC)
    try:
        with FileLock(data_dir / LOCK_NAME, timeout=0):
            report = third_party.import_history(data_dir, now=now)
    except Timeout as error:
        typer.echo("FAILED: the daily run holds the lock; try again when it finishes", err=True)
        raise typer.Exit(1) from error
    except (third_party.ThirdPartyError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    for line in third_party.summary(report):
        typer.echo(line)
    typer.echo(f"report: {third_party.write_report(data_dir, report, now)}")
    if found := third_party.problems(report):
        for line in found:
            typer.echo(f"FAILED: {line}", err=True)
        raise typer.Exit(1)


@circulars_app.command("search")
def circulars_search(
    from_year: Annotated[int, typer.Option(help="First year to search.")] = 2005,
    to_year: Annotated[int, typer.Option(help="Last year to search.")] = 0,
    out: Annotated[Path | None, typer.Option(help="Where to write the candidate list.")] = None,
    audit: Annotated[bool, typer.Option(help="Spend 3 requests checking a window.")] = True,
) -> None:
    """Find cost-rate circulars (P0-16) and write the candidate list for the owner to approve.

    One request per year, paced at 4 a minute. Stops cleanly when the run's budget is spent
    (ADR 0017 allows 60): re-run with a later `--from-year` to continue.
    """
    today = datetime.now(IST).date()
    last = to_year or today.year
    transport = nse_web.nse_transport()
    report: dict[str, Any] | None = None
    candidates: list[nse_circulars.Circular] = []
    per_year: dict[int, tuple[int, int]] = {}
    try:
        if audit:
            report = nse_circulars.audit_window(transport, date(last, 1, 1), today)
            if report["truncated"]:
                # a large gap means the response was cut, and nothing it returned can be trusted
                typer.echo(f"FAILED: the window looks truncated: {report}", err=True)
                raise typer.Exit(1)
            if report["discrepancy"]:
                typer.echo(
                    f"note: {report['discrepancy']} circular(s) differ between a whole window "
                    "and its halves, so one read can omit one: "
                    f"{report['missing_from_whole'] + report['only_in_whole']}. Reading each year "
                    f"{nse_circulars.DEFAULT_PASSES}x and unioning, and the candidate list cannot "
                    "be certified complete from this endpoint alone."
                )
        for year in range(from_year, last + 1):
            if nse_web.requests_left() < nse_circulars.DEFAULT_PASSES + 1:
                typer.echo(f"stopped before {year}: this run's NSE budget is spent", err=True)
                break
            rows = nse_circulars.search(
                transport, date(year, 1, 1), min(date(year, 12, 31), today), window_days=366
            )
            hits = nse_circulars.cost_candidates(rows)
            per_year[year] = (len(rows), len(hits))
            candidates.extend(hits)
            typer.echo(f"{year}: {len(rows)} circulars, {len(hits)} candidates")
    except (
        nse_circulars.CircularsError,
        nse_web.NseBlockedError,
        nse_web.NseMovedError,
        nse_web.NseBudgetError,
    ) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    target = out or Path("docs/research") / f"p0-16-circular-candidates-{today.isoformat()}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        nse_circulars.candidate_report(candidates, per_year=per_year, audit=report, today=today),
        encoding="utf-8",
    )
    typer.echo(f"{len(candidates)} candidates -> {target} ({nse_web.requests_made()} requests)")


@data_app.command("fetch")
def fetch_files(
    listing: Annotated[Path, typer.Argument(exists=True, help="One NSE URL or file per line.")],
    into: Annotated[str, typer.Option(help="Folder under QP_DATA_DIR.")] = "inbox",
) -> None:
    """Fetch a short list of NSE files, one at a time (ADR 0017). Safe to run again."""
    data_dir = _data_dir()
    entries = [
        s for line in listing.read_text(encoding="utf-8").splitlines() if (s := line.strip())
    ]
    try:
        result = nse_files.fetch_all(nse_web.nse_transport(), entries, data_dir, data_dir / into)
    except (nse_web.NseBlockedError, nse_web.NseMovedError, ValueError, OSError) as error:
        typer.echo(f"STOPPED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{len(result.saved)} held, {nse_web.requests_made()} requests")
    for url in result.not_found:
        typer.echo(f"not found: {url}", err=True)
    if result.left:
        typer.echo(f"{len(result.left)} left for the next run", err=True)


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
    """Compare SmartAPI daily candles with the stored bhavcopy. Stores nothing: only the daily
    run, with its restatement check, writes prices_broker."""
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
    typer.echo(f"{frame.height} candles fetched (compared only, not stored)")
    if unknown:
        typer.echo(f"not in the scrip master: {', '.join(unknown)}", err=True)
    report = smartapi.cross_check(Path(data_dir), frame).filter(
        pl.col("symbol").is_in(list(wanted)) & pl.col("date").is_between(first, last)
    )
    with pl.Config(tbl_rows=-1, tbl_hide_dataframe_shape=True):
        typer.echo(report if report.height else "no bhavcopy rows to compare in that range")
    if unknown:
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
            nse=lambda: NseMcp(Path(data_dir) / "cache" / "nse_mcp"),
            previous_session=calendar.previous_session,
            latest=lambda: latest,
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
