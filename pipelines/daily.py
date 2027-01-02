"""`qp run daily`: process every pending session in order, then exit (ADR 0006)."""

import logging
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import yaml
from filelock import FileLock, Timeout

from pipelines.state import State
from pipelines.steps import Step, StepDeferred
from qp.data import nse_web
from qp.data.calendar import IST, NseCalendar

LOCK_NAME = "daily.lock"
ECO_FLAG = "eco.flag"  # written by the mode agent (P2-09)
CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
EXIT_CODES = {
    "success": 0,
    "nothing_pending": 0,
    "failed": 1,
    "halted": 2,
    "deferred": 3,
    "locked": 4,
}
log = logging.getLogger("qp.daily")


@dataclass(frozen=True)
class Outcome:
    status: str
    detail: str = ""
    alert: bool = False  # tell the owner even of a status that is usually quiet

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]


def max_pending_sessions(config_dir: Path = CONFIG_DIR) -> int:
    raw = yaml.safe_load((config_dir / "risk_limits.yaml").read_text(encoding="utf-8"))
    return int(raw["data"]["max_pending_sessions_to_catch_up"])


def eco_deadline(config_dir: Path = CONFIG_DIR) -> time:
    raw = yaml.safe_load((config_dir / "modes.yaml").read_text(encoding="utf-8"))
    return time.fromisoformat(raw["eco"]["daily_run_deadline_ist"])


@dataclass(frozen=True)
class RunContext:
    data_dir: Path
    now: datetime
    calendar: NseCalendar
    steps: Sequence[Step]
    max_pending: int
    notify: Callable[[str], None]
    catch_up_all: bool = False
    # once per run; returns a note when something went wrong, and never fails the run
    news: Callable[..., str] | None = None
    # once per run, given the latest completed session: fetch again what is still unchecked and
    # return a note while something is; never fails the run
    recheck: Callable[[date], str | None] | None = None


def _news(context: RunContext, *, only_if_stale: bool = False) -> str:
    """News runs after the sessions, so a slow source or Claude call can never delay prices.
    With `only_if_stale` (nothing was pending) it skips unless the last collection is old."""
    if context.news is None:
        return ""
    try:
        note = context.news(only_if_stale=only_if_stale)
    except Exception as error:
        log.warning("news failed: %s", error)
        note = f"{type(error).__name__}: {error}"
    return f" News: {note}" if note else ""


def _recheck(context: RunContext, latest: date) -> str:
    if context.recheck is None:
        return ""
    try:
        note = context.recheck(latest)
    except nse_web.NseRecordError:  # a refusal that could not be saved: the run must fail
        raise
    except Exception as error:
        log.warning("price recheck failed: %s", error)
        note = f"price recheck failed: {type(error).__name__}: {error}"
    return f" {note}." if note else ""


def run_daily(context: RunContext) -> Outcome:
    context.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(context.data_dir / LOCK_NAME, timeout=0):
            return _locked_run(context)
    except Timeout:
        return Outcome("locked", "another run holds the lock")


def _locked_run(context: RunContext) -> Outcome:
    run_id = uuid.uuid4().hex
    with State(context.data_dir / "state.duckdb") as state:
        state.start_run(run_id, context.now)
        try:
            outcome = _process(context, state, run_id)
        except Exception as error:
            log.exception("daily run failed")
            outcome = Outcome("failed", f"{type(error).__name__}: {error}")
        state.finish_run(run_id, datetime.now(IST), outcome.status, outcome.detail)

    if outcome.alert or outcome.status not in ("nothing_pending", "deferred"):
        try:
            context.notify(f"qp daily run: {outcome.status}. {outcome.detail}")
        except Exception as error:  # an alert channel must never change the run's result
            log.warning("notification failed: %s", error)
    return outcome


def _process(context: RunContext, state: State, run_id: str) -> Outcome:
    calendar = context.calendar
    latest = calendar.last_completed_session(context.now)
    done = state.last_completed_session()
    # With no history there is nothing to catch up: start from the latest completed session.
    pending = [latest] if done is None else calendar.sessions_between(done, latest)
    if not pending:
        prices = _recheck(context, latest)
        note = _news(context, only_if_stale=True)  # weekends and holidays still collect, rarely
        return Outcome("nothing_pending", f"up to date at {done}{prices}{note}", alert=bool(prices))

    if len(pending) > context.max_pending and not context.catch_up_all:
        return Outcome(
            "halted",
            f"{len(pending)} sessions pending ({pending[0]} to {pending[-1]}), limit "
            f"{context.max_pending}. Check the data, then run: qp run daily --catch-up-all"
            + _recheck(context, latest)
            + _news(context),
        )

    if (context.data_dir / ECO_FLAG).exists():
        deadline = datetime.combine(calendar.next_session(latest), eco_deadline(), IST)
        if context.now < deadline:
            return Outcome("deferred", f"Eco mode; runs by {deadline:%Y-%m-%d %H:%M} IST")

    notes: dict[str, None] = {}  # in order, each once, however many sessions repeat it
    for session in pending:
        try:
            failure = _run_session(state, run_id, session, context.steps, notes)
        except StepDeferred as wait:  # the next run does the news
            return Outcome("deferred", f"{session}: {wait}{_joined(notes)}")
        if failure:
            prices = _recheck(context, latest)
            return Outcome(
                "failed", f"{session}: {failure}{_joined(notes)}{prices}{_news(context)}"
            )
        state.complete_session(run_id, session)
    prices = _recheck(context, latest)
    return Outcome(
        "success",
        f"processed {len(pending)} session(s) up to {pending[-1]}{_joined(notes)}{prices}"
        f"{_news(context)}",
    )


def _joined(notes: Iterable[str]) -> str:
    return "".join(f" {note}." for note in notes)


def _run_session(
    state: State, run_id: str, session: date, steps: Sequence[Step], notes: dict[str, None]
) -> str:
    """Run the steps for one session. Returns a failure description, or "" if none failed. A note
    a step returns is recorded and added to `notes`; if it means "degraded", the steps that need
    that one are skipped, but the session goes on."""
    ok: set[str] = set()
    for step in steps:
        missing = [need for need in step.needs if need not in ok]
        if step.run is None or missing:
            reason = "not built" if step.run is None else f"needs {', '.join(missing)}"
            state.record_step(run_id, session, step.name, "skipped", reason)
            continue
        try:
            note = step.run(session)
        except StepDeferred as wait:
            state.record_step(run_id, session, step.name, "deferred", str(wait))
            raise
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            state.record_step(run_id, session, step.name, "failed", detail)
            log.exception("step %s failed for %s", step.name, session)
            return f"step {step.name} failed: {detail}"
        # one mechanism: a step may return a note, and its registry entry says what a note means
        status = step.note_means if note else "ok"
        state.record_step(run_id, session, step.name, status, note or "")
        if note:
            label = step.name if status == "ok" else f"{step.name} {status}"
            notes[f"{label}: {note}"] = None
        if status != "ok":
            log.warning("%s %s %s: %s", session, step.name, status, note)
            continue
        ok.add(step.name)
        log.info("%s %s ok", session, step.name)
    return ""
