"""The step registry for the daily run (system spec §8).

A step with `run=None` is not built yet: it is skipped, and so is every step that needs it.
Later tickets replace `None` with the real function.
"""

import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import polars as pl
import yaml

from qp.data.broker_jobs import CandleSource, daily_symbols, fetch_broker_sessions
from qp.data.calendar import IST
from qp.data.nse_files import NOTE_LENGTH
from qp.data.nse_mcp import (
    PASSING,
    CheckReport,
    NseMcp,
    NseMcpError,
    accepted_differences,
    block_reason,
    check_closes,
    read_report,
    recent_statuses,
    since_last_pass,
    stored_closes,
    write_report,
)
from qp.data.smartapi import (
    FINAL_AFTER,
    Credentials,
    SmartApiClient,
    SmartApiError,
    download_scrip_master,
    read_broker_prices,
)
from qp.data.store import scan_prices
from qp.data.update import MissingDataError, update_day

log = logging.getLogger("qp.daily")
MIN_FREE_BYTES = 1_000_000_000
MAX_UNCHECKED_SESSIONS = 3  # NSE check not passing this many sessions in a row is alerted
PARTLY_VERIFIED_WARN = 5  # from this many partly verified sessions in a row, the note says so
CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"

# Opens a candle source (used as a context manager) and returns it with the symbol-to-token map.
BrokerFactory = Callable[
    [], tuple[AbstractContextManager[CandleSource] | CandleSource, Mapping[str, str]]
]


class StepDeferred(Exception):  # noqa: N818 (a signal, not an error)
    """The step cannot run yet (e.g. the close is not final); the session stays pending and the
    run ends as "deferred", without an alert."""


@dataclass(frozen=True)
class Step:
    name: str
    # may return a note, which the owner sees in the run's result and alert; it never fails the run
    run: Callable[[date], str | None] | None
    needs: tuple[str, ...] = ()
    # what a note means: "ok", the step still did its job and steps that need it run (a blocked
    # bhavcopy: the broker's prices serve the day); "degraded", its output is missing or stale, so
    # it is not recorded as "ok" and steps that need it are skipped
    note_means: Literal["ok", "degraded"] = "ok"


def allowed_etfs(config_dir: Path = CONFIG_DIR) -> list[str]:
    raw = yaml.safe_load((config_dir / "risk_limits.yaml").read_text(encoding="utf-8"))
    return [str(symbol) for symbol in raw["instruments"]["allowed_etfs"]]


def smartapi_broker(data_dir: Path) -> BrokerFactory:
    def open_source() -> tuple[SmartApiClient, Mapping[str, str]]:
        credentials = Credentials.from_env()  # first, so a missing setting costs no download
        tokens = download_scrip_master(data_dir, datetime.now(IST).date())
        return SmartApiClient(credentials), tokens

    return open_source


def _blocked_note(report: CheckReport) -> str:
    """What the run's result and alert say when NSE MCP refused the check (ADR 0023), else ""."""
    if not report.blocked:
        return ""
    return f"blocked, `qp data nse-mcp-clear` to retry ({report.blocked})"[:NOTE_LENGTH]


def _unchecked_too_long(folder: Path, target: date, status: str, detail: str) -> str:
    """The note when the check has not passed for `MAX_UNCHECKED_SESSIONS` sessions in a row,
    else "". It never fails the run (ADR 0027). Not for `blocked`: the run's note already tells
    the owner (ADR 0023). Partly verified sessions are passed over: they neither count nor reset
    (ADR 0024)."""
    if status == "blocked":
        return ""
    earlier = recent_statuses(folder, target, MAX_UNCHECKED_SESSIONS - 1)
    if len(earlier) == MAX_UNCHECKED_SESSIONS - 1 and not PASSING & set(earlier):
        return (
            f"the NSE MCP check has not passed for {MAX_UNCHECKED_SESSIONS} sessions "
            f"up to {target} ({status}: {detail})"
        )[:NOTE_LENGTH]
    return ""


def _expected_symbols(data_dir: Path, etfs: Sequence[str], target: date, today: int) -> int:
    """How many daily symbols a full day holds: the larger of the target day's count (`today`) and
    that of the stored session before it, so a short day cannot shrink it (ADR 0024)."""
    try:
        before = daily_symbols(data_dir, etfs, on_or_before=target - timedelta(days=1))
    except MissingDataError:
        return today
    return max(today, len(before))


def _hold_suspect(
    folder: Path,
    previous: Mapping[str, Any],
    report: CheckReport,
    status: str,
    *,
    detail: str,
    blocked: str,
) -> None:
    """A suspect session stays suspect until a passing check confirms every symbol that differed,
    or the owner has accepted it: an ordinary pass tolerates a few unverified symbols, and one of
    those may be the one that differed. Raises while it stays suspect, keeping the earlier
    mismatches in the report."""
    if previous.get("status") != "suspect":
        return
    before = previous.get("mismatches") or {}
    accepted = accepted_differences(folder, report.session)
    still = [s for s in before if s not in report.confirmed and s not in accepted]
    if not still and status in PASSING:
        report.accepted.update({s: accepted[s] for s in before if s in accepted})
        return
    if report.mismatches:  # record what this run found without losing the earlier ones
        report.mismatches = {**{s: tuple(before[s]) for s in still}, **report.mismatches}
        write_report(folder, report, "suspect", detail)
    names = f"; not confirmed or accepted: {', '.join(still)}" if still else ""
    raise RuntimeError(
        f"{report.session}: still suspect (see checks/nse_mcp/{report.session}.json){names} "
        f"{blocked}".rstrip()
    )


def _not_passed(folder: Path, report: CheckReport, status: str, detail: str) -> str:
    """A check that did not pass and found no mismatch. On a partly verified night (ADR 0024) the
    note for the run's result and alert; else a note only if it has gone on too long."""
    if not report.lag_only:
        log.warning("NSE MCP check %s for %s: %s", status, report.session, detail)
        return _unchecked_too_long(folder, report.session, status, detail)
    unpassed, partly = since_last_pass(folder, report.session)
    note = (
        f"{report.session}: only partly verified, not a pass: {report.checked} of "
        f"{report.in_scope} daily symbols confirmed against NSE (its bulk quotes had moved on); "
        f"{partly + 1} partly verified session(s) in a row since the last passing check"
    )
    if partly + 1 >= PARTLY_VERIFIED_WARN:
        note += f". NEEDS A LOOK: the cross-check has not fully passed for {unpassed + 1} sessions"
    log.warning("NSE MCP check %s", note)
    return note


def nse_check_step(
    data_dir: Path,
    nse: Callable[[], NseMcp] | None,
    previous_session: Callable[[date], date] | None,
    etfs: Sequence[str] | None,
    latest: Callable[[], date] | None = None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> Callable[[date], str | None]:
    clients: list[NseMcp] = []  # one client per run, so the rate limit holds across sessions

    def nse_check(session: date) -> str | None:
        """Compare the previous session's stored closes with NSE's MCP server (it lags a day).

        Scope: the daily symbols and allowed ETFs. A confirmed close mismatch fails the step and
        stays `suspect` until a later check passes and confirms every symbol that differed (e.g.
        after importing that day's bhavcopy), or the owner has accepted it.
        `skipped` or `incomplete` never fail the run; after `MAX_UNCHECKED_SESSIONS` sessions in
        a row without a pass, a note alerts the owner (ADR 0027).

        The one exception (ADR 0024, `CheckReport.lag_only`): on a normal night where NSE's bulk
        quotes had moved on, the whole sample was confirmed and closes were held for nearly all
        the daily symbols, the step returns a note, so it is recorded as `degraded` and the owner
        is alerted. Such a session is not a pass, and does
        not count towards those sessions or reset them.

        A refusal (ADR 0023) gives the status `blocked`, which is not a pass and never fails the
        run by itself, and a returned note for the run's result and alert. Nothing is sent while it
        is in force."""
        if nse is None or previous_session is None:
            return None
        target = previous_session(session)
        folder = data_dir / "checks" / "nse_mcp"
        prices = scan_prices(data_dir).filter(pl.col("date") == target).collect()
        stored = stored_closes(prices, read_broker_prices(data_dir), target)
        etf_list = list(etfs) if etfs is not None else allowed_etfs()
        try:
            scope = set(daily_symbols(data_dir, etf_list, on_or_before=target))
            expected = _expected_symbols(data_dir, etf_list, target, len(scope))
        except MissingDataError:
            scope, expected = set(stored["symbol"]), 0  # unknown: nothing is exempt
        previous = read_report(folder, target)
        differed = list(previous.get("mismatches") or {})
        held = stored.filter(pl.col("symbol").is_in(sorted(scope))).height
        # a symbol that differed is checked again even if it has left the daily list
        stored = stored.filter(pl.col("symbol").is_in(sorted(scope | set(differed))))
        report, detail = CheckReport(target), ""
        if reason := block_reason(data_dir):
            status, detail, report.blocked = "blocked", reason, reason
        elif stored.is_empty():
            status, detail = "skipped", "no stored closes"
        else:
            try:
                if not clients:
                    clients.append(nse())
                accepted = accepted_differences(folder, target)
                if accepted:
                    log.warning("NSE check %s: owner-accepted differences %s", target, accepted)
                broker_rows = stored.filter(pl.col("source") == "smartapi")["symbol"].to_list()
                report = check_closes(
                    clients[0],
                    stored,
                    target,
                    required=differed,
                    priority=sorted(broker_rows),
                    accepted=accepted,
                )
                report.in_scope, report.held = expected, held
                # A normal night is the run on the session's own evening. NSE's bulk quotes move
                # on at the next session, so a run on a later day (next morning, weekend) only
                # sees a sample, which is expected, not a lag problem (P0-24).
                normal_night = (
                    latest is not None
                    and session == latest()
                    and now().astimezone(IST).date() == session
                )
                unexplained = report.status not in ("suspect", "blocked")
                if normal_night and not report.bulk_current and unexplained:
                    # A normal night: NSE should still hold this session in its bulk quotes.
                    # Sampling here means the one-day lag assumption is wrong; do not pass.
                    report.lag_problem = True
                    detail = "bulk quotes already past the session on a normal night"
                status, detail = report.status, report.blocked or detail
            except NseMcpError as error:  # a check, not a data source
                status, detail = "skipped", str(error)
        blocked = _blocked_note(report)
        _hold_suspect(folder, previous, report, status, detail=detail, blocked=blocked)
        write_report(folder, report, status, detail)
        if status == "suspect":
            raise RuntimeError(
                f"{target}: stored closes differ from NSE for {len(report.mismatches)} symbols "
                f"(stored, NSE): {report.mismatches} {blocked}".rstrip()
            )
        passed = status in PASSING
        partial = "" if passed else _not_passed(folder, report, status, detail)
        return blocked or partial or None

    return nse_check


def default_steps(
    data_dir: Path,
    *,
    sessions_through: Callable[[date], Sequence[date]] | None = None,
    broker: BrokerFactory | None = None,
    etfs: Sequence[str] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
    nse: Callable[[], NseMcp] | None = None,
    previous_session: Callable[[date], date] | None = None,
    latest: Callable[[], date] | None = None,
    official: Callable[[date], str | None] | None = None,
    risk_flags: Callable[[date], str | None] | None = None,
) -> list[Step]:
    """`sessions_through(day)` gives `day` and every later completed session, so one SmartAPI
    request per symbol covers a whole catch-up."""

    def health_check(_: date) -> None:
        free = shutil.disk_usage(data_dir).free
        if free < MIN_FREE_BYTES:
            raise RuntimeError(f"only {free / 1e9:.1f} GB free on the data drive")

    def market_data(session: date) -> None:
        try:
            update_day(data_dir, session)
            return
        except MissingDataError as no_file:
            if broker is None or sessions_through is None:
                raise
            try:
                source, tokens = broker()
            except SmartApiError as error:
                raise MissingDataError(f"{no_file}; SmartAPI unavailable: {error}") from None
        symbols = daily_symbols(
            data_dir, etfs if etfs is not None else allowed_etfs(), on_or_before=session
        )
        sessions = list(sessions_through(session))
        if isinstance(source, AbstractContextManager):
            with source as api:
                report = fetch_broker_sessions(data_dir, api, tokens, symbols, sessions, now=now)
        else:
            report = fetch_broker_sessions(data_dir, source, tokens, symbols, sessions, now=now)
        if session in report.deferred:
            raise StepDeferred(
                f"no bhavcopy in the inbox and SmartAPI closes for {session} are taken only "
                f"after {FINAL_AFTER:%H:%M} IST"
            )

    checking = nse is not None and previous_session is not None
    fetching = [Step("official_bhavcopy", official, needs=("health_check",))] if official else []
    # nothing needs the flags yet, so they run after prices and their check
    flagging = (
        [Step("risk_flags", risk_flags, needs=("health_check",), note_means="degraded")]
        if risk_flags
        else []
    )
    return [
        Step("health_check", health_check),
        *fetching,
        Step(
            "market_data",
            market_data,
            needs=("health_check", *(("official_bhavcopy",) if official else ())),
        ),
        Step(
            "nse_check",
            nse_check_step(data_dir, nse, previous_session, etfs, latest, now=now)
            if checking
            else None,
            needs=("market_data",),
            note_means="degraded",  # a blocked check is not recorded as "ok"
        ),
        *flagging,
        Step("quality_checks", None, needs=("market_data",)),
        Step("features", None, needs=("quality_checks",)),
        Step("signals", None, needs=("features",)),
        Step("orders", None, needs=("signals",)),
        Step("reconciliation", None, needs=("orders",)),
        Step("report", None, needs=("health_check",)),
    ]
