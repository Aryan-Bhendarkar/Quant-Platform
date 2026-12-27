"""The step registry for the daily run (system spec §8).

A step with `run=None` is not built yet: it is skipped, and so is every step that needs it.
Later tickets replace `None` with the real function.
"""

import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import polars as pl
import yaml

from qp.data.broker_jobs import CandleSource, daily_symbols, fetch_broker_sessions
from qp.data.calendar import IST
from qp.data.nse_files import NOTE_LENGTH
from qp.data.nse_mcp import (
    CheckReport,
    NseMcp,
    NseMcpError,
    accepted_differences,
    block_reason,
    check_closes,
    read_report,
    read_status,
    recent_statuses,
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
PASSING = frozenset({"ok", "sampled"})  # NSE check statuses that count as a pass
MAX_UNCHECKED_SESSIONS = 3  # NSE check not passing this many sessions in a row fails the run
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


def _fail_if_unchecked_too_long(folder: Path, target: date, status: str, detail: str) -> None:
    """Fail the run when the check has not passed for `MAX_UNCHECKED_SESSIONS` sessions in a row.
    Not for `blocked`: only the owner can end that, and the run's note tells them (ADR 0023)."""
    if status == "blocked":
        return
    earlier = recent_statuses(folder, target, MAX_UNCHECKED_SESSIONS - 1)
    if len(earlier) == MAX_UNCHECKED_SESSIONS - 1 and not PASSING & set(earlier):
        raise RuntimeError(
            f"the NSE MCP check has not passed for {MAX_UNCHECKED_SESSIONS} sessions "
            f"up to {target} ({status}: {detail})"
        )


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
        stays `suspect` until a later check passes (e.g. after importing that day's bhavcopy).
        `skipped` or `incomplete` do not fail the run, unless the check has not passed for
        `MAX_UNCHECKED_SESSIONS` sessions in a row.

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
        except MissingDataError:
            scope = set(stored["symbol"])
        stored = stored.filter(pl.col("symbol").is_in(sorted(scope)))
        report, detail = CheckReport(target), ""
        if reason := block_reason(data_dir):
            status, detail, report.blocked = "blocked", reason, reason
        elif stored.is_empty():
            status, detail = "skipped", "no stored closes"
        else:
            try:
                if not clients:
                    clients.append(nse())
                previous = read_report(folder, target)
                accepted = accepted_differences(folder, target)
                if accepted:
                    log.warning("NSE check %s: owner-accepted differences %s", target, accepted)
                broker_rows = stored.filter(pl.col("source") == "smartapi")["symbol"].to_list()
                report = check_closes(
                    clients[0],
                    stored,
                    target,
                    required=list(previous.get("mismatches", {})),
                    priority=sorted(broker_rows),
                    accepted=accepted,
                )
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
        if status not in PASSING and read_status(folder, target) == "suspect":
            raise RuntimeError(
                f"{target}: still suspect (see checks/nse_mcp/{target}.json) {blocked}".rstrip()
            )
        write_report(folder, report, status, detail)
        if status == "suspect":
            raise RuntimeError(
                f"{target}: stored closes differ from NSE for {len(report.mismatches)} symbols "
                f"(stored, NSE): {report.mismatches} {blocked}".rstrip()
            )
        if status not in PASSING:
            log.warning("NSE MCP check %s for %s: %s", status, target, detail)
            _fail_if_unchecked_too_long(folder, target, status, detail)
        return blocked or None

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
