"""What `qp status` and `qp report daily` say (ticket P1-10). Reads only, writes nothing.

Fails closed: whatever is missing or unreadable is a problem, never a clean result. It is
operational, not research, so it reads the latest sessions (close verification, ADR 0024). It
shows no price and no return."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import duckdb

from qp.data import nse_mcp, nse_web
from qp.data.broker_jobs import daily_symbols
from qp.data.calendar import CalendarError, NseCalendar
from qp.risk.killswitch import KillSwitch

SESSIONS_SHOWN = 5
NAMES_SHOWN = 5
_DONE = ("success", "nothing_pending", "deferred")  # deferred: the session shows as pending
NO_BOOK = (
    "Positions, orders, P&L and signals: not available. This version records no positions or "
    "orders and the daily run computes no signals; this does not mean there are none at the broker."
)


@dataclass
class Snapshot:
    halted: bool = True
    kill: str = ""
    run: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)  # of the last run, those not "ok"
    closes: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        """2 halted, as the daily run uses it; 1 a problem or something unknown; else 0."""
        if self.halted:
            return 2
        return 1 if self.problems else 0


def _no_figures(text: str) -> str:
    """Text written elsewhere (the run record, an error) with its figures taken out: a failed NSE
    check records the closes that differed, and no price or return is shown here."""
    return re.sub(r"\d+\.\d+", "#", re.sub(r"\{[^}]*\}?", "{not shown}", text))


def _kill_switch(data_dir: Path, out: Snapshot) -> None:
    try:
        status = KillSwitch(data_dir).status()
    except Exception as error:  # whatever goes wrong, the answer is not "running"
        out.kill = f"Kill switch: HALTED (its state cannot be read: {error})"
        return
    out.halted = status.halted
    if not status.halted:
        out.kill = "Kill switch: not halted"
        return
    halt = f", halt id {status.halt_id}" if status.halt_id else ""
    out.kill = f"Kill switch: HALTED ({status.reason}{halt}). Do not trade."


def _last_run(data_dir: Path, out: Snapshot) -> tuple[bool, date | None]:
    """Fill in the last run; return whether the record was read, and the last completed session."""
    path = data_dir / "state.duckdb"
    if not path.is_file():
        out.problems.append(f"no daily run is recorded (no {path.name})")
        return False, None
    try:
        with duckdb.connect(str(path), read_only=True) as con:
            run = con.execute(
                "select run_id, status, started_at, ended_at, detail from runs "
                "order by started_at desc limit 1"
            ).fetchone()
            done = con.execute("select max(session) from completed_sessions").fetchone()
            steps = (
                con.execute(
                    "select session, step, status, detail from run_steps "
                    "where run_id = ? and status not in ('ok', 'skipped') order by session, step",
                    [run[0]],
                ).fetchall()
                if run
                else []
            )
            # from any run: a later one with nothing to do does not clear a failed check
            checked = con.execute(
                "select s.session, s.status from run_steps s join runs r using (run_id) "
                "where s.step = 'nse_check' order by r.started_at desc, s.session desc limit 1"
            ).fetchone()
    except duckdb.Error as error:
        why = _no_figures(str(error))
        out.problems.append(f"the run record cannot be read (is a run in progress?): {why}")
        return False, None
    if run is None:
        out.problems.append("no daily run is recorded")
        return False, None
    _, status, started, ended, detail = run
    out.run.append(f"Last daily run: {status}, started {started}, ended {ended or 'never'}")
    if detail:
        out.run.append(f"  {_no_figures(detail)}")
    out.steps = [
        f"{session} {step}: {what} {_no_figures(why)}".rstrip()
        for session, step, what, why in steps
    ]
    if status not in _DONE:
        out.problems.append(f"last daily run: {status}" + ("" if ended else " (never finished)"))
    if checked and checked[1] == "failed":
        out.problems.append(f"the latest NSE check step failed (session {checked[0]})")
    return True, done[0] if done else None


def _pending(
    calendar: NseCalendar, latest: date, done: date | None, max_pending: int, out: Snapshot
) -> None:
    out.run.append(f"Last session processed: {done or 'none'}; latest completed session: {latest}")
    if done is None:
        out.problems.append("no session has been processed")
        return
    if done > latest:
        out.problems.append(
            f"the last session processed, {done} is after the latest completed session {latest}: "
            "check the clock and the run record"
        )
        return
    try:
        pending = calendar.sessions_between(done, latest)
    except CalendarError as error:
        out.problems.append(f"trading calendar: {error}")
        return
    if pending:
        over = ", above the catch-up limit" if len(pending) > max_pending else ""
        out.problems.append(f"{len(pending)} session(s) pending{over}")


def _check_text(folder: Path, session: date) -> str:
    """What the NSE cross-check said about `session` (ADR 0024)."""
    report = nse_mcp.read_report(folder, session)
    if not report:
        if (folder / f"{session.isoformat()}.json").exists():
            return "the check report cannot be read"
        return "no NSE check yet"
    status = str(report.get("status"))
    if status == "suspect":
        return "SUSPECT: NSE showed a different close"
    if report.get("lag_only") is True:
        return (
            f"only partly verified ({report.get('checked')} of {report.get('in_scope')} confirmed)"
        )
    return f"NSE check {status}" + ("" if status in nse_mcp.PASSING else ", not passed")


def _verified_text(data_dir: Path, session: date, etfs: Sequence[str]) -> tuple[str, int]:
    """Which of the daily symbols' stored closes may be used, and how many of them may."""
    symbols = daily_symbols(data_dir, etfs, on_or_before=session)
    found = nse_mcp.close_verification(data_dir, session, symbols)
    good = found.asked - len(found.unverified)
    text = f"{good} of {found.asked} closes verified"
    if found.unverified:
        first = sorted(found.unverified)[:NAMES_SHOWN]
        more = len(found.unverified) - len(first)
        why = "; ".join(f"{s}: {found.unverified[s]}" for s in first)
        text += f"; UNVERIFIED {len(found.unverified)} ({why}" + (
            f"; and {more} more)" if more else ")"
        )
    return text, good


def _closes(
    data_dir: Path,
    calendar: NseCalendar,
    latest: date,
    *,
    done: date | None,
    etfs: Sequence[str],
    out: Snapshot,
) -> None:
    folder = data_dir / "checks" / "nse_mcp"
    sessions = [latest]
    try:
        while len(sessions) < SESSIONS_SHOWN:
            sessions.insert(0, calendar.previous_session(sessions[0]))
    except CalendarError as error:
        out.problems.append(f"trading calendar: {error}")
    for session in sessions:
        check = _check_text(folder, session)
        try:
            verified, good = _verified_text(data_dir, session, etfs)
        except Exception as error:  # no prices, a broken file: unknown, never verified
            verified, good = f"closes cannot be checked: {_no_figures(str(error))}", 0
            out.problems.append(f"{session}: closes cannot be checked")
        out.closes.append(f"{session}: {check}; {verified}")
        if "cannot be read" in check:
            out.problems.append(f"{session}: {check}")
        if session == done and not good:
            out.problems.append(f"no verified close for the last processed session {session}")
    _every_report(folder, sessions, out)


def _every_report(folder: Path, shown: Sequence[date], out: Snapshot) -> None:
    """Problems in any check report, however old: a suspect session stays suspect until a later
    check clears it, and an unreadable report may hide one. And a latest check that failed."""
    newest: tuple[date, str | None] | None = None
    for file in sorted(folder.glob("*.json")):
        try:
            session = date.fromisoformat(file.stem)
        except ValueError:
            continue  # accepted.json
        status = nse_mcp.read_status(folder, session)
        newest = session, status
        text = _check_text(folder, session)
        unreadable = "cannot be read" in text
        if session not in shown and (unreadable or status == "suspect"):
            out.closes.append(f"{session}: {text}")
            if unreadable:
                out.problems.append(f"{session}: {text}")
        if status == "suspect":
            out.problems.append(f"{session} is suspect")
    if newest and newest[1] == "failed":
        out.problems.append(f"the latest NSE check ({newest[0]}) failed")


def collect(data_dir: Path, *, now: datetime, etfs: Sequence[str], max_pending: int) -> Snapshot:
    """The state of `data_dir`, which must exist, as it is at `now`."""
    out = Snapshot()
    _kill_switch(data_dir, out)
    read, done = _last_run(data_dir, out)
    try:
        calendar = NseCalendar.load()
        latest = calendar.last_completed_session(now)
    except CalendarError as error:
        out.problems.append(f"trading calendar: {error}")
    else:
        if read:
            _pending(calendar, latest, done, max_pending, out)
        _closes(data_dir, calendar, latest, done=done, etfs=etfs, out=out)
    for name, block in (("NSE", nse_web.block_reason), ("NSE MCP", nse_mcp.block_reason)):
        if reason := block(data_dir):
            out.blocks.append(f"{name} requests are blocked: {reason}")
            out.problems.append(f"{name} requests are blocked: {reason}")
    return out


def _verdict(snapshot: Snapshot) -> list[str]:
    if snapshot.problems:
        return [f"- {problem}" for problem in snapshot.problems]
    return ["- none found in what was read (see what is not available above)"]


def status_lines(snapshot: Snapshot) -> list[str]:
    return [
        snapshot.kill,
        *snapshot.run,
        "Closes (daily symbols):",
        *(f"  {line}" for line in snapshot.closes or ["unknown"]),
        *snapshot.blocks,
        NO_BOOK,
        "Problems:",
        *_verdict(snapshot),
    ]


def report_markdown(snapshot: Snapshot, now: datetime) -> str:
    sections = (
        ("Problems", _verdict(snapshot)),
        ("Kill switch", [snapshot.kill]),
        ("Daily run", snapshot.run or ["unknown"]),
        ("Steps of the last run that were not ok", snapshot.steps or ["none recorded"]),
        ("Closes (daily symbols)", snapshot.closes or ["unknown"]),
        ("Data sources", snapshot.blocks or ["no NSE block recorded"]),
        ("Positions and signals", [NO_BOOK]),
    )
    lines = [f"# qp daily report, {now:%Y-%m-%d %H:%M %Z}"]
    for title, body in sections:
        items = [f"- {line.strip().removeprefix('- ')}" for line in body]
        lines += ["", f"## {title}", "", *items]
    return "\n".join(lines) + "\n"
