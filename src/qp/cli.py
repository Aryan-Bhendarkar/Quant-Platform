"""Command-line entry point (`qp`)."""

import http.client
import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import polars as pl
import typer
from dotenv import load_dotenv
from filelock import FileLock, Timeout

from pipelines import notify
from pipelines.daily import LOCK_NAME, RunContext, max_pending_sessions, run_daily
from pipelines.news import news_job
from pipelines.steps import allowed_etfs, default_steps, smartapi_broker
from qp.data import (
    corporate_actions,
    liquidity_universe,
    nse_circulars,
    nse_files,
    nse_mcp,
    nse_web,
    official_bhavcopy,
    quality,
    sectors,
    security_master,
    smartapi,
    third_party,
    universe_membership,
    verify,
)
from qp.data import inbox as inbox_import
from qp.data.bhavcopy import BhavcopyError
from qp.data.broker_jobs import daily_symbols
from qp.data.calendar import IST, CalendarError, NseCalendar
from qp.data.nse_mcp import NseMcp
from qp.data.store import ConflictError, import_file, scan_prices
from qp.data.update import MissingDataError, update_day
from qp.monitor import commands as monitor_commands
from qp.risk.marks import UNCHECKED_LIMIT
from qp.validation.holdout import HoldoutError, holdout_start, research_prices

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
universe_app = typer.Typer(help="Point-in-time index membership (P0-06).", no_args_is_help=True)
data_app.add_typer(universe_app, name="universe")
sectors_app = typer.Typer(help="Sector labels for the sector cap.", no_args_is_help=True)
data_app.add_typer(sectors_app, name="sectors")


# sessions whose missing official file every daily run asks for again: the limit and one over
RECHECK_SESSIONS = UNCHECKED_LIMIT + 1


def _sessions_back(calendar: NseCalendar, latest: date, count: int) -> list[date]:
    days = [latest]
    while len(days) < count:
        days.append(calendar.previous_session(days[-1]))
    return days[::-1]


def _data_dir() -> Path:
    data_dir = os.environ.get("QP_DATA_DIR")
    if not data_dir:
        typer.echo("QP_DATA_DIR is not set", err=True)
        raise typer.Exit(1)
    return Path(data_dir)


def _stop_if_nse_blocked(data_dir: Path) -> None:
    """ADR 0017 clause 6 / ADR 0021: no NSE request while a refusal is in force."""
    if reason := nse_web.block_reason(data_dir):
        typer.echo(f"Blocked: {reason}", err=True)
        typer.echo("Nothing was sent. To allow NSE requests again: qp data nse-clear", err=True)
        raise typer.Exit(1)


def _stop_if_nse_mcp_blocked(data_dir: Path) -> None:
    """ADR 0023: no verification against NSE MCP while its refusal is in force."""
    if reason := nse_mcp.block_reason(data_dir):
        typer.echo(f"Blocked: {reason}", err=True)
        typer.echo(
            "No verification written. Use --no-mcp, or after checking: qp data nse-mcp-clear",
            err=True,
        )
        raise typer.Exit(1)


def _remember_nse_refusal(data_dir: Path, error: BaseException) -> None:
    """A refusal (also one wrapped by the circular search) is stored for the next run."""
    refusal = error if isinstance(error, nse_web.NseBlockedError) else error.__cause__
    if isinstance(refusal, nse_web.NseBlockedError):
        if warning := nse_web.remember_refusal(data_dir, refusal):
            typer.echo(f"Blocked: {warning}", err=True)
        else:
            typer.echo("Blocked: recorded; clear with `qp data nse-clear`.", err=True)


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
    data_dir = _data_dir()
    _stop_if_nse_blocked(data_dir)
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
        # an ordinary failed request (HTTP 500, a dropped connection): reported, not retried
        OSError,
        http.client.HTTPException,
        third_party.ThirdPartyError,
    ) as error:
        _remember_nse_refusal(data_dir, error)
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    target = out or Path("docs/research") / f"p0-16-circular-candidates-{today.isoformat()}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        nse_circulars.candidate_report(candidates, per_year=per_year, audit=report, today=today),
        encoding="utf-8",
    )
    typer.echo(f"{len(candidates)} candidates -> {target} ({nse_web.requests_made()} requests)")


@circulars_app.command("prove")
def circulars_prove(
    note: Annotated[Path, typer.Option(exists=True, help="The candidate list to check.")],
    out: Annotated[Path, typer.Option(help="Where to write the evidence.")],
    from_year: Annotated[int, typer.Option(help="First year to check.")] = 2005,
) -> None:
    """Prove the circular search missed nothing (P0-18): read every half year, keep the responses,
    and compare with the candidate list. A response already held is not asked for again."""
    data_dir = _data_dir()
    _stop_if_nse_blocked(data_dir)
    transport = nse_web.nse_transport()
    proofs: list[nse_circulars.WindowProof] = []
    try:
        for start, end in nse_circulars.half_years(from_year, datetime.now(IST).date()):
            proof = nse_circulars.prove_window(transport, data_dir, start, end)
            proofs.append(proof)
            typer.echo(f"{start}..{end}: {proof.raw_rows} rows ({nse_web.requests_made()} sent)")
        report = nse_circulars.proof_report(proofs, note=note.read_text(encoding="utf-8"))
    except (
        nse_circulars.CircularsError,
        nse_web.NseBlockedError,
        nse_web.NseMovedError,
        nse_web.NseBudgetError,
        # an ordinary failed request (HTTP 500, a dropped connection): reported, not retried
        OSError,
        http.client.HTTPException,
        third_party.ThirdPartyError,
    ) as error:
        _remember_nse_refusal(data_dir, error)
        typer.echo(f"FAILED: {error} ({nse_web.requests_made()} requests)", err=True)
        raise typer.Exit(1) from error
    out.write_text(report, encoding="utf-8", newline="\n")
    typer.echo(f"{len(proofs)} windows -> {out} ({nse_web.requests_made()} requests)")


@data_app.command("fetch")
def fetch_files(
    listing: Annotated[Path, typer.Argument(exists=True, help="One NSE URL or file per line.")],
    into: Annotated[str, typer.Option(help="Folder under QP_DATA_DIR.")] = "inbox",
) -> None:
    """Fetch a short list of NSE files, one at a time (ADR 0017). Safe to run again."""
    data_dir = _data_dir()
    _stop_if_nse_blocked(data_dir)
    entries = [
        s for line in listing.read_text(encoding="utf-8").splitlines() if (s := line.strip())
    ]
    try:
        result = nse_files.fetch_all(nse_web.nse_transport(), entries, data_dir, data_dir / into)
    except (nse_web.NseBlockedError, nse_web.NseMovedError, ValueError, OSError) as error:
        _remember_nse_refusal(data_dir, error)
        typer.echo(f"STOPPED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{len(result.saved)} held, {nse_web.requests_made()} requests")
    for url in result.not_found:
        typer.echo(f"not found: {url}", err=True)
    if result.left:
        typer.echo(f"{len(result.left)} left for the next run", err=True)


@universe_app.command("download")
def universe_download() -> None:
    """Download the marketcalls index-membership data files from GitHub, pinned and hashed, into
    raw/third_party/. Data only: the project's code is not run."""
    transport = third_party.UrllibTransport()
    try:
        folder = universe_membership.download_membership(
            _data_dir(), transport, now=datetime.now(UTC)
        )
    except (universe_membership.UniverseError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{universe_membership.SOURCE}: {folder}")


@universe_app.command("build")
def universe_build() -> None:
    """Build reference/universe_membership.parquet from the latest download, checked against the
    dataset's own month-end lists. Refuses the whole build on any disagreement."""
    try:
        summary = universe_membership.build_membership(_data_dir(), now=datetime.now(UTC))
    except (universe_membership.UniverseError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"revision {summary['revision']}")
    for index, entry in summary["indices"].items():
        typer.echo(
            f"{index}: {entry['covered_from']} to {entry['covered_through']}, "
            f"{entry['month_end_lists_checked']} month-end lists matched"
        )


@sectors_app.command("import")
def sectors_import(
    file: Annotated[Path, typer.Argument(help="Constituent list CSV downloaded by hand.")],
    allow_smaller: Annotated[
        bool, typer.Option(help="Accept a list much smaller than the one held.")
    ] = False,
) -> None:
    """Import an NSE Indices constituent list as the sector labels. No request is sent."""
    try:
        count = sectors.import_list(
            _data_dir(), file, now=datetime.now(UTC), allow_smaller=allow_smaller
        )
    except (sectors.SectorError, OSError, UnicodeDecodeError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{count} symbols labelled")


@sectors_app.command("coverage")
def sectors_coverage() -> None:
    """Share of the liquid universe with a sector label, by year, before the holdout."""
    data_dir = _data_dir()
    try:
        found = sectors.load(data_dir, liquidity_universe.load_history(data_dir))
        universe = pl.read_parquet(data_dir / "reference" / "liquid_universe.parquet")
    except (sectors.SectorError, liquidity_universe.LiquidityError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    report = sectors.coverage(universe, found, before=security_master.holdout_start())
    yearly = (
        report.group_by(pl.col("asof").dt.year().alias("year"))
        .agg(pl.col("share").mean(), pl.col("share").min().alias("worst_month"))
        .sort("year")
    )
    for year, mean, worst in yearly.iter_rows():
        typer.echo(f"{year}: {mean:.0%} labelled (worst month {worst:.0%})")
    if found.unmatched:
        typer.echo(f"in the list but not matched (another ISIN): {', '.join(found.unmatched)}")


@data_app.command("verify-plan")
def verify_plan(
    out: Annotated[Path, typer.Option(help="Where to write the owner's download list.")] = Path(
        "docs/owner-downloads-verification.md"
    ),
    seed: Annotated[int, typer.Option(help="Random seed: same data and seed, same list.")] = (
        verify.SEED
    ),
) -> None:
    """List the official bhavcopy files the owner downloads by hand to verify the history."""
    data_dir = _data_dir()
    prices = scan_prices(data_dir)
    plan = verify.build_plan(
        prices,
        verify.load_actions(data_dir),
        seed=seed,
        periods=verify.must_include_periods(),
    )
    now = datetime.now(UTC)
    verify.write_plan(plan, out, seed=seed, today=now.date())
    record = data_dir / "checks" / verify.VERIFICATION_DIR / "plan.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    body = {"seed": seed, "generated_at": now.isoformat(), "dates": [str(p.day) for p in plan]}
    record.write_text(json.dumps(body, indent=1), encoding="utf-8")
    typer.echo(f"{len(plan)} dates written to {out}")


@data_app.command("verify")
def verify_data(
    report: Annotated[Path, typer.Option(help="Where to write the report.")] = Path(
        "docs/research/verification-report.md"
    ),
    no_mcp: Annotated[bool, typer.Option("--no-mcp", help="Skip the NSE MCP comparison.")] = False,
    months: Annotated[int, typer.Option(help="Symbol-months to compare with NSE MCP.")] = (
        verify.MCP_MONTHS
    ),
    seed: Annotated[int, typer.Option(help="Seed for the MCP sample.")] = verify.SEED,
) -> None:
    """Compare stored rows with official bhavcopy files and NSE MCP; write the report and the
    verified flag of every source-year. Exits 1 if any compared row differs."""
    data_dir = _data_dir()
    if not no_mcp:
        _stop_if_nse_mcp_blocked(data_dir)
    now = datetime.now(UTC)
    prices = scan_prices(data_dir)
    file_results = verify.verify_files(prices, verify.official_files(data_dir))
    mcp_results: list[dict[str, Any]] = []
    requests = 0
    if not no_mcp:
        latest = prices.select(pl.col("date").max()).collect().item()
        previous = (latest.year, latest.month - 1) if latest.month > 1 else (latest.year - 1, 12)
        sample = verify.sample_symbol_months(
            prices, seed=seed, count=months, last_full_month=previous
        )
        mcp = NseMcp(data_dir / "cache" / "nse_mcp", data_dir=data_dir)
        try:
            mcp_results = verify.verify_mcp(prices, mcp, sample)
        except nse_web.NseRecordError as error:
            typer.echo(f"Blocked: {error}", err=True)
            raise typer.Exit(1) from error
        requests = mcp.requests
        _stop_if_nse_mcp_blocked(data_dir)  # refused part-way: no flags from a partial comparison
    flags = verify.verified_flags(prices, file_results, mcp_results)
    planned: list[date] = []
    plan_file = data_dir / "checks" / verify.VERIFICATION_DIR / "plan.json"
    if plan_file.exists():
        have = {r["date"] for r in file_results if r["date"] is not None}
        planned = [
            d
            for d in (date.fromisoformat(t) for t in json.loads(plan_file.read_text())["dates"])
            if d not in have
        ]
    verify.write_flags(data_dir, flags, now)
    verify.write_report(
        report,
        now=now,
        flags=flags,
        file_results=file_results,
        mcp_results=mcp_results,
        delisted=verify.delisted_check(prices),
        planned_missing=planned,
        mcp_requests=requests,
    )
    differing = sum(1 for r in file_results if r["date"] is not None and not r["clean"])
    differing += sum(1 for r in mcp_results if r["error"] is None and not r["clean"])
    verified = sum(1 for f in flags.values() if f["verified"])
    typer.echo(
        f"{len(file_results)} official files, {len(mcp_results)} MCP symbol-months "
        f"({requests} requests), {differing} differing; {verified} of {len(flags)} source-years "
        f"verified; report: {report}"
    )
    if differing:
        raise typer.Exit(1)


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


@data_app.command("inbox")
def inbox_data(
    settle: Annotated[
        float, typer.Option(help="Leave files saved less than this many seconds ago.")
    ] = 10.0,
) -> None:
    """File every reference file in QP_DATA_DIR/inbox/ under raw/, unchanged, and log its SHA-256.
    Broken or unknown files move to inbox/rejected/ with a reason; nothing is deleted."""
    data_dir = _data_dir()
    try:
        with FileLock(data_dir / "inbox.lock", timeout=0):
            outcomes = inbox_import.process_inbox(
                data_dir,
                bhavcopy_lock=lambda: FileLock(data_dir / LOCK_NAME, timeout=0),
                settle_seconds=settle,
            )
    except Timeout as error:
        typer.echo("FAILED: another `qp data inbox` is running", err=True)
        raise typer.Exit(1) from error
    if not outcomes:
        typer.echo(f"the inbox is empty ({data_dir / inbox_import.INBOX})")
        return
    for outcome in outcomes:
        typer.echo(f"{outcome.status:<9} {outcome.name}: {outcome.detail}")
    count = {s: sum(o.status == s for o in outcomes) for s in ("filed", "duplicate", "rejected")}
    typer.echo(
        f"{count['filed']} filed, {count['duplicate']} duplicate, {count['rejected']} rejected"
    )
    if count["rejected"]:
        typer.echo(
            f"see the .reason.txt files in {data_dir / inbox_import.INBOX / 'rejected'}", err=True
        )
        raise typer.Exit(1)


@data_app.command("security-master")
def security_master_data() -> None:
    """Rebuild the security master (permanent ids across renames and delistings) from the filed
    reference files and the price store, and print the first-day classification."""
    data_dir = _data_dir()
    try:
        inputs = security_master.load_inputs(data_dir)
        master = security_master.build(inputs)
        report = security_master.first_day_report(master, inputs, data_dir)
        folder = security_master.write_master(master, data_dir, inputs.listing_date)
    except (security_master.SecurityMasterError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    report.write_csv(folder / "first_day_report.csv")
    for key, value in sorted(master.stats.items()):
        typer.echo(f"{key}: {value}")
    first = str(inputs.runs["first_date"].min())
    typer.echo(f"tickers on {first} missing from today's scrip master: {report.height}")
    by_class = report.group_by("class").agg(pl.len().alias("n"), pl.col("share").sum())
    for row in by_class.iter_rows(named=True):
        typer.echo(
            f"  {row['class']}: {row['n']} tickers, {row['share']:.2%} of that day's traded value"
        )
    typer.echo(f"wrote {folder}")


@data_app.command("liquid-universe")
def liquid_universe_data() -> None:
    """Build reference/liquid_universe.parquet: the top 200 EQ securities by 6-month median traded
    value at every month-end before the holdout (P0-15). Replaces the file; a second run gives the
    same table. No website is contacted."""
    data_dir = _data_dir()
    try:
        table, path = liquidity_universe.build_and_write(data_dir)
    except (liquidity_universe.LiquidityError, HoldoutError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    months = table["asof"].unique().sort()
    typer.echo(
        f"{table.height} rows, {months.len()} month-ends {months[0]} to {months[-1]}, "
        f"coverage {', '.join(table['coverage'].unique().sort().to_list())}"
    )
    typer.echo(f"wrote {path}")


def _research_prices_frame(data_dir: Path, columns: list[str]) -> pl.DataFrame:
    """Price rows before the holdout (CLAUDE.md rule 5), through the sanctioned loader."""
    try:
        return research_prices(data_dir).select(columns).collect()
    except (HoldoutError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error


@data_app.command("actions")
def actions_data() -> None:
    """Build reference/corporate_actions.parquet from the NSE corporate-action CSVs in
    raw/corporate_actions and the hand-recorded actions (kept only where the prices show them),
    add the clean-ratio price jumps with no action as `inferred` rows (reported, never applied),
    and print what could not be parsed or matched."""
    from qp.features import store as feature_store  # noqa: PLC0415

    data_dir = _data_dir()
    history_file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    history = pl.read_parquet(history_file) if history_file.exists() else None
    try:
        raw = pl.concat(
            [corporate_actions.read_nse_files(data_dir), corporate_actions.read_recorded()]
        )
    except (corporate_actions.ActionsError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    prices = _research_prices_frame(data_dir, ["date", "symbol", "series", "close"])
    built = corporate_actions.build_actions(raw, history, prices)
    actions = built.frame
    inferred = quality.inferred_actions(
        quality.explain_moves(quality.big_moves(prices), actions, history)
    )
    table = pl.concat([actions, inferred.select(actions.columns)]).sort("ex_date", "symbol", "kind")
    cutoff = holdout_start()
    unmatched = corporate_actions.unmatched_actions(
        table.filter(pl.col("status") != "inferred"),
        prices["symbol"].unique().to_list(),
        history,
        cutoff,
    )
    file = corporate_actions.write_actions(table, data_dir)
    for key, value in built.report.items():
        typer.echo(f"{key}: {value}")
    recorded = actions.filter(pl.col("source") == corporate_actions.RECORDED_FILE.name)
    applied = recorded.filter(pl.col("status") == corporate_actions.APPLIED).height
    typer.echo(f"recorded by hand: {applied} applied, {recorded.height - applied} rejected")
    typer.echo(
        f"inferred (clean ratio, no action; NOT applied, owner to confirm): {inferred.height}"
    )
    typer.echo(
        f"actions before {cutoff} on a symbol that never traded (listed, not dropped): "
        f"{unmatched.height}"
    )
    for row in unmatched.head(15).iter_rows(named=True):
        typer.echo(f"  {row['symbol']} {row['ex_date']} {row['kind']} {row['ratio']}")
    typer.echo(f"wrote {file} ({table.height} rows)")
    if stale := feature_store.stale_reason(data_dir):
        typer.echo(f"WARNING: {stale}")


@data_app.command("check")
def check_data() -> None:
    """Quality report over the research prices: duplicate rows, zero or negative prices, missing
    sessions (NSE calendar) and one-day moves over 40% with no applied action. Exits 1 on any
    failure."""
    data_dir = _data_dir()
    try:
        actions = corporate_actions.read_actions(data_dir)
    except (corporate_actions.ActionsError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    prices = _research_prices_frame(
        data_dir, ["date", "symbol", "series", "open", "high", "low", "close"]
    )
    if prices.is_empty():
        typer.echo("FAILED: no research prices", err=True)
        raise typer.Exit(1)
    calendar = NseCalendar.load()
    first: date = prices["date"].min()  # type: ignore[assignment]
    last: date = prices["date"].max()  # type: ignore[assignment]
    sessions: list[date] = []
    unverified: list[int] = []
    for year in range(first.year, last.year + 1):
        try:
            year_sessions = calendar.sessions_between(date(year - 1, 12, 31), date(year, 12, 31))
        except CalendarError:
            unverified.append(year)
            continue
        sessions += [day for day in year_sessions if first <= day <= last]
    history_file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    history = pl.read_parquet(history_file) if history_file.exists() else None
    report = quality.run_checks(prices, actions, sorted(set(sessions)), unverified, history)
    typer.echo(f"rows checked: {report.rows} ({first} to {last})")
    typer.echo(f"duplicate rows: {report.duplicates}")
    typer.echo(f"zero, negative or missing prices: {report.bad_prices}")
    typer.echo(f"sessions with no rows: {len(report.missing_sessions)}")
    typer.echo(f"price dates that are not sessions: {len(report.extra_dates)}")
    if report.unverified_years:
        typer.echo(
            f"UNVERIFIED: no NSE holiday list for {report.unverified_years[0]}-"
            f"{report.unverified_years[-1]} ({len(report.unverified_years)} years): "
            "missing days there cannot be certified (add the circulars to nse_holidays.toml)"
        )
    typer.echo(
        f"moves over 40%: {report.moves}; explained by an applied action: {report.explained}; "
        f"unexplained: {report.unexplained.height} ({report.inferred} look like a clean ratio)"
    )
    for row in report.unexplained.head(15).iter_rows(named=True):
        guess = row["inferred_factor"]
        typer.echo(
            f"  {row['symbol']} {row['date']} {row['prev_close_row']:.2f} -> {row['close']:.2f} "
            f"(x{row['ratio']:.3f})" + (f" looks like x{guess:.4g}" if guess else "")
        )
    if report.failures:
        typer.echo("FAILED: " + "; ".join(report.failures), err=True)
        raise typer.Exit(1)
    typer.echo("OK")


def _plain(text: str) -> str:
    """ASCII only: the Windows console (cp1252) cannot print the arrows the doc uses."""
    return text.replace("\u2192", "->").replace("\u2013", "-").encode("ascii", "replace").decode()


@data_app.command("todo")
def todo_data(
    file: Annotated[
        Path | None, typer.Option("--file", help="The owner-downloads list (default: the repo's).")
    ] = None,
    show_all: Annotated[
        bool, typer.Option("--all", help="Also list what is already up to date.")
    ] = False,
) -> None:
    """Print the manual downloads still outstanding, with the exact NSE / niftyindices page."""
    data_dir = _data_dir()
    source = file or Path(__file__).resolve().parents[2] / "docs" / "owner-downloads.md"
    try:
        items = inbox_import.parse_todo(source.read_text(encoding="utf-8"))
    except (OSError, inbox_import.InboxError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    verification = source.with_name("owner-downloads-verification.md").is_file()
    rows = inbox_import.read_manifest(data_dir)
    statuses = inbox_import.outstanding(items, rows, datetime.now(IST).date(), verification)
    shown = [s for s in statuses if show_all or s.reason]
    section = ""
    for status in shown:
        if status.item.section != section:
            section = status.item.section
            typer.echo(_plain(f"\n{section}"))
        typer.echo(_plain(f"  [{'TODO' if status.reason else 'ok  '}] {status.item.label}"))
        if status.reason:
            typer.echo(_plain(f"         why:   {status.reason}"))
        if status.reason or show_all:
            typer.echo(_plain(f"         where: {status.item.where}"))
    waiting = sum(bool(s.reason) for s in statuses)
    typer.echo(f"\n{waiting} outstanding. Save the files into {data_dir / inbox_import.INBOX},")
    typer.echo("then run: qp data inbox")
    if manual := inbox_import.manual_items(items):
        typer.echo("\nNot checkable by file (yours to track):")
        for item in manual:
            typer.echo(_plain(f"  - {item.label}"))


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
            nse=lambda: NseMcp(Path(data_dir) / "cache" / "nse_mcp", data_dir=Path(data_dir)),
            previous_session=calendar.previous_session,
            latest=lambda: latest,
            official=official_bhavcopy.step(
                Path(data_dir), previous_session=calendar.previous_session
            ),
            risk_flags=nse_files.reg_ind_step(
                Path(data_dir),
                previous_session=calendar.previous_session,
                next_session=calendar.next_session,
            ),
        ),
        max_pending=max_pending_sessions(),
        recheck=lambda day: official_bhavcopy.recheck(
            Path(data_dir), _sessions_back(calendar, day, RECHECK_SESSIONS)
        ),
        notify=notify.telegram,
        catch_up_all=catch_up_all,
        news=news_job(
            Path(data_dir),
            latest=lambda: latest,
            symbols=lambda day: daily_symbols(Path(data_dir), allowed_etfs(), on_or_before=day),
            advise=True,
            previous_session=calendar.previous_session,
        ),
    )
    outcome = run_daily(context)
    typer.echo(f"{outcome.status}: {outcome.detail}")
    raise typer.Exit(outcome.exit_code)


@data_app.command("flags")
def flags_data(
    asof: Annotated[
        str, typer.Option(help="Show the flags in force for trades on this date (YYYY-MM-DD).")
    ] = "",
) -> None:
    """Build the point-in-time risk flags from the held REG_IND files (P1-11)."""
    from qp.data import risk_flags  # noqa: PLC0415

    data_dir = _data_dir()
    try:
        day = date.fromisoformat(asof) if asof else None
    except ValueError as error:
        typer.echo(f"failed: --asof {asof!r} is not a date (YYYY-MM-DD)", err=True)
        raise typer.Exit(1) from error
    try:
        calendar = NseCalendar.load()
        built = nse_files.rebuild(
            data_dir, next_session=calendar.next_session, now=datetime.now(IST)
        )
    except (risk_flags.FlagsUnavailable, risk_flags.RiskFlagError, CalendarError) as error:
        typer.echo(f"failed: {error}", err=True)
        raise typer.Exit(1) from error
    first, last = built.snapshots["as_of"].min(), built.snapshots["as_of"].max()
    typer.echo(f"{built.snapshots.height} snapshot(s), {first!s} to {last!s}")
    for flag, count in built.rows.group_by("flag").len().sort("flag").iter_rows():
        typer.echo(f"  {flag}: {count}")
    if day:
        try:
            in_force = risk_flags.flags_at(
                built,
                day,
                next_session=calendar.next_session,
                previous_session=calendar.previous_session,
            )
        except risk_flags.FlagsUnavailable as error:
            typer.echo(f"unknown on {day}: {error}", err=True)
            raise typer.Exit(1) from error
        typer.echo(f"{in_force.height} flag rows in force on {day}")


features_app = typer.Typer(help="Feature store (P1-01).", no_args_is_help=True)
app.add_typer(features_app, name="features")


@features_app.command("build")
def features_build() -> None:
    """Build the feature table for all research history (before the holdout)."""
    import time  # noqa: PLC0415

    from qp.data.corporate_actions import adjusted_prices, read_actions  # noqa: PLC0415
    from qp.features.build import BuildError, build_features  # noqa: PLC0415

    data_dir = _data_dir()
    history_file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    if not history_file.exists():
        typer.echo(f"FAILED: no {history_file}: run `qp data security-master`", err=True)
        raise typer.Exit(1)
    try:
        history = pl.read_parquet(history_file)
        actions = read_actions(data_dir)
    except (corporate_actions.ActionsError, OSError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    if history.is_empty():
        typer.echo(f"FAILED: {history_file} is empty: renames would be lost", err=True)
        raise typer.Exit(1)
    started = time.perf_counter()

    def adjust(prices: pl.DataFrame) -> pl.DataFrame:
        return adjusted_prices(prices, actions, prices["date"].max(), history, keep_key=True)  # type: ignore[arg-type]

    try:
        report = build_features(data_dir, adjust, actions=actions)
    except Timeout as error:
        typer.echo("FAILED: another `qp features build` is running", err=True)
        raise typer.Exit(1) from error
    except BuildError as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"{report.rows} rows, {report.symbols} symbols, {report.first_date}..{report.last_date}, "
        f"{time.perf_counter() - started:.1f}s"
    )


def _market_data(data_dir: Path, name: str) -> Any:
    """What a backtest of `name` may see: prices and features before the holdout, adjusted as of
    the last research day, the point-in-time universe and the delisted list."""
    from qp.data.corporate_actions import (  # noqa: PLC0415
        adjusted_prices,
        ex_dates,
        read_actions,
    )
    from qp.features.store import FeatureView  # noqa: PLC0415
    from qp.validation import backtest as bt  # noqa: PLC0415

    reference = data_dir / "reference"
    history = pl.read_parquet(reference / "security_master" / "symbol_history.parquet")
    etfs = sorted(allowed_etfs())
    research = research_prices(data_dir).filter(pl.col("series").is_in(["EQ", "BE", "BZ"]))
    sessions = research.select("date").unique().collect()["date"].to_list()
    universe = labels = None
    if name == "nifty200_momentum":
        universe = pl.read_parquet(reference / liquidity_universe.TABLE_NAME).filter(
            pl.col("asof") < holdout_start()
        )
        labels = sectors.load(data_dir, history)
    else:
        research = research.filter(pl.col("symbol").is_in(etfs))
    raw = research.select(
        "date", "symbol", "series", "open", "high", "low", "close", "volume", "turnover"
    ).collect()
    if raw.is_empty():
        raise bt.BacktestError(f"no price rows before the holdout in {data_dir}")
    actions = read_actions(data_dir).filter(pl.col("ex_date") < holdout_start())
    adjusted = adjusted_prices(
        raw,
        actions,
        max(sessions),
        history if history.height else None,
        keep_key=True,
    )
    if universe is not None:  # whole companies, so a renamed one keeps its history
        ids = universe["security_id"].drop_nulls().unique()
        names = universe["symbol"].unique()
        adjusted = adjusted.filter(
            pl.col("security_key").is_in(ids.implode())
            | pl.col("symbol").is_in(names.implode())
            | pl.col("symbol").is_in(etfs)
        )
    return bt.market_data(
        adjusted,
        FeatureView.open(data_dir),
        sessions,
        universe=universe,
        delisted=_delisted(data_dir),
        merged=_delisted(data_dir, "merged"),
        ex_dates=ex_dates(actions, history if history.height else None),
        sectors=labels,
    )


def _delisted(data_dir: Path, *statuses: str) -> Any:
    """`day` to the securities known on that day to be delisted or merged."""
    folder = data_dir / "reference" / "security_master"
    if not (folder / "securities.parquet").is_file():
        return None
    master = security_master.Master(
        securities=pl.read_parquet(folder / "securities.parquet"),
        symbol_history=pl.read_parquet(folder / "symbol_history.parquet"),
        name_history=pl.read_parquet(folder / "name_history.parquet"),
        links=pl.DataFrame(),
        unresolved=pl.DataFrame(),
        stats={},
        component={},
    )

    def on(day: date) -> frozenset[str]:
        known = security_master.securities_as_of(master, day)
        gone = known.filter(pl.col("status").is_in(list(statuses or ("delisted", "merged"))))
        return frozenset(gone["security_id"].to_list())

    return on


@app.command("validate")
def validate_strategy(
    strategy: Annotated[str, typer.Argument(help="Strategy name in config/strategies.yaml.")],
    capital: Annotated[
        int, typer.Option(help="Starting rupees (default: capital.paper_capital_inr).")
    ] = 0,
    out: Annotated[str, typer.Option(help="Folder for tearsheet.json and tearsheet.html.")] = "",
) -> None:
    """The backtest gate (P1-03): walk-forward with costs and tax against Nifty 50 TRI. Exit code
    0 only if every gate passes, 3 if passes rest mostly on assumed rates, else 1."""
    from qp.coverage import SurvivorOnlyError, require_full  # noqa: PLC0415
    from qp.validation import backtest as bt  # noqa: PLC0415
    from qp.validation import ledger, tearsheet, trials  # noqa: PLC0415
    from qp.validation.benchmark import BenchmarkError, load_tri  # noqa: PLC0415
    from qp.validation.validate import validate  # noqa: PLC0415

    data_dir = _data_dir()
    experiment = f"validate {strategy}"
    if strategy not in bt.STRATEGIES:
        typer.echo(f"FAILED: unknown strategy; known: {sorted(bt.STRATEGIES)}", err=True)
        raise typer.Exit(1)
    try:
        coverage = liquidity_universe.store_coverage(data_dir)
        require_full(coverage, experiment)
        data = _market_data(data_dir, strategy)
        benchmark, note = None, ""
        try:
            benchmark = load_tri(data_dir)
        except BenchmarkError as error:
            note = str(error)
        report = validate(
            strategy,
            data,
            coverage=coverage,
            benchmark=benchmark,
            benchmark_note=note,
            log=trials.TrialLog(ledger.default_path(), data_dir / "mlruns"),
            capital=Decimal(capital) if capital else None,
        )
    except (
        SurvivorOnlyError,
        bt.BacktestError,
        bt.HoldoutLeakError,
        sectors.SectorError,
    ) as error:
        typer.echo(f"REFUSED: {error}", err=True)
        raise typer.Exit(1) from error
    except (OSError, ValueError, ledger.LedgerError, pl.exceptions.PolarsError) as error:
        typer.echo(f"FAILED: {error}", err=True)
        raise typer.Exit(1) from error
    stamp = datetime.now(IST).strftime("%Y%m%d-%H%M%S")
    folder = Path(out) if out else data_dir / "reports" / "validation" / f"{strategy}-{stamp}"
    _, html_file = tearsheet.write(report, folder)
    for gate in report.gates:
        typer.echo(f"{gate.status}  {gate.name}: {gate.detail}")
        if gate.stressed:
            typer.echo(f"      at 0.50% brokerage before 2019-10-01: {gate.stressed}")
    typer.echo(f"tear sheet: {html_file}")
    raise typer.Exit(report.exit_code)


@data_app.command("nse-clear")
def nse_clear() -> None:
    """Owner only: allow NSE requests again after a refusal (ADR 0021). Nothing else clears it."""
    data_dir = _data_dir()
    if reason := nse_web.block_reason(data_dir):
        typer.echo(f"was blocked: {reason}")
    if nse_web.clear_block(data_dir):
        typer.echo("cleared: NSE requests are allowed again")
    else:
        typer.echo("NSE was not blocked; nothing to clear")


@data_app.command("nse-mcp-clear")
def nse_mcp_clear() -> None:
    """Owner only: allow NSE MCP requests again after a refusal (ADR 0023)."""
    data_dir = _data_dir()
    if reason := nse_mcp.block_reason(data_dir):
        typer.echo(f"was blocked: {reason}")
    if nse_mcp.clear_block(data_dir):
        typer.echo("cleared: NSE MCP requests are allowed again")
    else:
        typer.echo("NSE MCP was not blocked; nothing to clear")


monitor_commands.register(app, validate_strategy)

if __name__ == "__main__":
    app()
