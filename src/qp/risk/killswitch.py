"""PROTECTED. The kill switch: five triggers and a halt that survives restarts.

State is one JSON file, replaced atomically, plus one halt marker (an empty file with a unique
name) per recorded trip. A marker is created before the lock is taken, so a held lock or an open
handle on the state file (Windows refuses to replace one) cannot lose a halt. Any marker, no state
file, or one that cannot be read, is HALTED. A trip that could not write the state raises
`KillSwitchError`: the caller must stop and alert.

A new folder is HALTED too. `first_start` runs it once: a named person, over no journal events,
orders or sessions, no halt marker and no state file (rules rewrite, fix 14). Run it before any
order system is built.

After a halt the only way to a running state is `restart`, which alone removes markers. It needs a
named human, a post-mortem that cites the halt id and names every trigger of the halt, and a paper
pass: a JSON file `{"result": "pass", "halt_id": ..., "completed_at": <ISO time with zone, after
the latest trip>, "triggers": [every trigger of the halt], "reconciled": true}`. A second kill
within `REVIEW_WINDOW`, and a lifetime halt, also need a signed review: a file that cites the halt
id and has a line `Signed: <the human>`. Code cannot prove a human wrote them; it can only refuse to
start without them, and records their hashes.

A switch made with `practice=True` (its own folder, never the gate's or live's) is restarted by
`restart_practice`: a person and a one-line reason. The state file records which kind made the
folder, and each kind refuses the other's. A halt recorded over an unreadable state file has lost
its history, so its restart needs the signed review too.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
from filelock import FileLock

from qp.risk.config import TRIGGERS, RiskConfig

if TYPE_CHECKING:
    from qp.risk.gate import Order, Position

STATE_FILE = "kill_switch.json"
LOCK_TIMEOUT = 30
MARKER = ".marker"
FIRST_START = "first_start"
# the journal's tables (`qp.execution.journal`): a row in any of them is a history
JOURNAL_HISTORY = ("oms_events", "oms_orders", "oms_sessions", "oms_stops")
# waits between tries to replace or remove a file another process still has open
RETRY_SECONDS = (0.05, 0.1, 0.2, 0.4)


class KillSwitchError(Exception):
    """The halt could not be saved. The caller must stop and alert."""


class RestartRefused(Exception):  # noqa: N818 - a refusal, not a fault
    """A restart condition is missing: the switch stays halted."""


@dataclass(frozen=True)
class KillStatus:
    halted: bool
    reason: str
    halt_id: str | None = None
    # every trigger of the halt in force; empty if the halt cannot be read
    triggers: frozenset[str] = frozenset()
    lifetime: bool = False  # the halt is for the lifetime reference


@dataclass(frozen=True)
class Restart:
    """A past restart, and the halt it ended."""

    at: datetime
    halted_at: datetime  # the first trip of the halt it ended
    triggers: frozenset[str]
    lifetime: bool
    reviewed: bool


LIFETIME = "drawdown_ladder: lifetime"  # how the reason of a lifetime halt begins
LIFETIME_DRAWDOWN = Decimal("0.35")  # below the lifetime reference (rules rewrite, fix 8)
REVIEW_WINDOW = timedelta(days=365)


# Only these halts sell the book. The others freeze it: what is held stays, nothing is bought.
LIQUIDATING = frozenset({"drawdown_ladder", "manual"})


@dataclass(frozen=True, kw_only=True)
class Observations:
    """What the run saw. `None` means unknown, which fires the trigger, except `drawdown`: an
    unpriced holding makes it unknown, and the gate already refuses every buy then."""

    drawdown: Decimal | None
    reconciled: bool | None
    order_errors: int | None
    pending_sessions: int | None
    manual: bool = False


def evaluate(seen: Observations, config: RiskConfig) -> tuple[str, ...]:
    """The triggers that fire on `seen`."""
    errors, pending = seen.order_errors, seen.pending_sessions
    fired = {
        "drawdown_ladder": seen.drawdown is not None
        and seen.drawdown >= config.drawdown_ladder[-1].drawdown,
        "reconciliation_mismatch": seen.reconciled is not True,
        # a negative count is not a count: unknown
        "order_errors": errors is None
        or not 0 <= errors < config.orders.max_order_errors_before_halt,
        "stale_data": pending is None
        or not 0 <= pending <= config.data.max_pending_sessions_to_catch_up,
        "manual": seen.manual,
    }
    return tuple(name for name in TRIGGERS if fired[name])


@dataclass(frozen=True)
class FirePlan:
    """What `on_fire` asks of execution. Prices are not chosen here."""

    cancel: tuple[Order, ...]
    sell: dict[str, int]
    # None if the halt only freezes. Else the safe ETF, bought with the cash available, through
    # the gate as a `kill_switch` order
    buy: str | None
    stop_strategies: bool
    alert: str


def fire_plan(
    config: RiskConfig,
    holdings: Mapping[str, Position],
    open_orders: Sequence[Order],
    triggers: frozenset[str],
) -> FirePlan:
    """What the halt in force asks for. Only a drawdown or manual halt sells."""
    if not triggers & LIQUIDATING:
        why = ", ".join(sorted(triggers)) or "unreadable halt"
        return FirePlan(
            cancel=tuple(open_orders),
            sell={},
            buy=None,
            stop_strategies=True,
            alert=(
                f"KILL SWITCH ({why}): cancel {len(open_orders)} order(s); the book is frozen, "
                "nothing is sold. Strategies are stopped."
            ),
        )
    safe = config.kill_switch.safe_etf
    sell = {s: p.quantity for s, p in sorted(holdings.items()) if s != safe and p.quantity > 0}
    return FirePlan(
        cancel=tuple(open_orders),
        sell=sell,
        buy=safe,
        stop_strategies=True,
        alert=(
            f"KILL SWITCH: cancel {len(open_orders)} order(s), sell {sell}, "
            f"move to {safe}. Strategies are stopped."
        ),
    )


def _check_aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")


def _current(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events of the halt in force: those after the last restart or the first start."""
    start = max(
        (i + 1 for i, e in enumerate(events) if e["kind"] in ("restart", FIRST_START)), default=0
    )
    return events[start:]


def _triggers(events: list[dict[str, Any]]) -> set[str]:
    return {e["trigger"] for e in events if e.get("trigger") in TRIGGERS}


def _is_lifetime(events: list[dict[str, Any]]) -> bool:
    return any(str(e.get("reason", "")).startswith(LIFETIME) for e in events)


def _first_trip(halt: list[dict[str, Any]], restart: dict[str, Any]) -> datetime:
    return min(datetime.fromisoformat(e["at"]) for e in halt or [restart])


def _past(events: list[dict[str, Any]]) -> list[Restart]:
    out, start = [], 0
    for index, event in enumerate(events):
        if event["kind"] == FIRST_START:
            start = index + 1
        if event["kind"] != "restart":
            continue
        halt = events[start:index]
        out.append(
            Restart(
                datetime.fromisoformat(event["at"]),
                _first_trip(halt, event),
                frozenset(_triggers(halt)),
                _is_lifetime(halt),
                "review_sha256" in event or "reason_practice" in event,
            )
        )
        start = index + 1
    return out


def _event(trigger: str | None, reason: str, at: datetime, marker: str | None) -> dict[str, Any]:
    return {
        "kind": "trip",
        "at": at.isoformat(),
        "reason": reason,
        "trigger": trigger,
        "marker": marker,
    }


def _marker_name(trigger: str, now: datetime) -> str:
    return f"halt--{trigger}--{int(now.timestamp() * 1e6)}--{uuid.uuid4().hex}{MARKER}"


def _from_marker(name: str, now: datetime) -> dict[str, Any]:
    """The event a marker stands for. One with a name we did not write names no trigger."""
    try:
        _, trigger, stamp, _ = name.split("--")
        at = datetime.fromtimestamp(int(stamp) / 1e6, UTC)
    except (ValueError, OverflowError, OSError):
        return _event(None, "unrecognised halt marker", now, name)
    if trigger not in TRIGGERS:
        return _event(None, "unrecognised halt marker", now, name)
    return _event(trigger, f"{trigger}: from its halt marker", at, name)


def _create(path: Path) -> None:
    with open(path, "xb") as handle:
        os.fsync(handle.fileno())


def _retry(action: Callable[[], object]) -> None:
    for wait in RETRY_SECONDS:
        try:
            action()
            return
        except OSError:
            time.sleep(wait)
    action()


def _valid(state: Any, practice: bool) -> bool:
    """A state file is trusted only if whole, and running only if its last event is a restart."""
    try:
        if state["version"] != 1 or not isinstance(state["halted"], bool):
            return False
        if not isinstance(state["halt_id"], str) or not isinstance(state["events"], list):
            return False
        if state["halted"]:
            current = _current(state["events"])
            return bool(current) and all(
                isinstance(e["reason"], str) and datetime.fromisoformat(e["at"]).tzinfo is not None
                for e in current
            )
        last = state["events"][-1]
        if last["kind"] == FIRST_START:  # only as the whole history: anywhere else it hides one
            human = last["human"]
            return len(state["events"]) == 1 and isinstance(human, str) and bool(human)
        keys: tuple[str, ...] = ("human", "post_mortem_sha256", "paper_pass_sha256")
        if practice and state.get("practice") is True and "reason_practice" in last:
            keys = ("human", "reason_practice")
        return last["kind"] == "restart" and all(
            isinstance(last[key], str) and last[key] for key in keys
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def _check_no_history(journal: Path) -> None:
    """Refuse a first start over a journal that holds, or may hold, anything."""
    if not journal.exists():
        if journal.with_name(journal.name + ".wal").exists():
            raise RestartRefused("the journal is gone but its write-ahead log is not")
        return
    try:
        with duckdb.connect(str(journal), read_only=True) as con:
            held = {str(row[0]) for row in con.execute("show tables").fetchall()}
            for table in JOURNAL_HISTORY:
                query = f"select 1 from {table} limit 1"  # noqa: S608 - a name from our own list
                if table in held and con.execute(query).fetchone():
                    raise RestartRefused(f"the journal already has rows in {table}")
            seen = "select 1 from oms_meta where key = 'restarts_seen'"
            if "oms_meta" in held and con.execute(seen).fetchone():
                raise RestartRefused("the journal has seen a restart")
    except duckdb.Error as error:
        raise RestartRefused(f"the journal cannot be read: {error}") from error


def _read_document(name: str, path: Path, halt_id: str) -> bytes:
    try:
        content = path.read_bytes()
    except OSError as error:
        raise RestartRefused(f"no {name}: {error}") from error
    if halt_id.encode() not in content:
        raise RestartRefused(f"the {name} does not cite halt {halt_id}")
    return content


def _check_paper_pass(
    content: bytes, halt_id: str, triggers: set[str], after: datetime, now: datetime
) -> None:
    try:
        record = json.loads(content.decode("utf-8"))
        result, cited = record["result"], record["halt_id"]
        completed = datetime.fromisoformat(record["completed_at"])
        covered = record["triggers"]
        reconciled = record["reconciled"]
    except (ValueError, KeyError, TypeError) as error:
        raise RestartRefused(f"the paper pass is not a pass record: {error!r}") from error
    if result != "pass" or cited != halt_id:
        raise RestartRefused(f"the paper pass does not say that halt {halt_id} passed")
    if reconciled is not True:
        raise RestartRefused("the paper pass did not end reconciled")
    if completed.tzinfo is None or not after < completed <= now:
        raise RestartRefused("the paper pass is not dated after the halt, and up to now")
    missing = triggers - set(map(str, covered)) if isinstance(covered, list) else triggers
    if not isinstance(covered, list) or missing:
        raise RestartRefused(f"the paper pass does not cover: {sorted(missing)}")


class KillSwitch:
    def __init__(self, folder: Path, *, practice: bool = False) -> None:
        self.path = folder / STATE_FILE
        self.practice = practice

    def _read(self) -> tuple[dict[str, Any] | None, str]:
        try:
            state = json.loads(self.path.read_bytes().decode("utf-8"))
        except FileNotFoundError:
            return None, "no kill switch state"
        except (OSError, ValueError):
            state = None
        # a gate switch reads a practice folder's state too, and keeps it practice
        practice = self.practice or (isinstance(state, dict) and state.get("practice") is True)
        if not _valid(state, practice):
            return None, "kill switch state is unreadable"
        return state, ""

    def _markers(self) -> list[str] | None:
        """The halt markers held, or None if the folder cannot be listed."""
        try:
            names = os.listdir(self.path.parent)
        except FileNotFoundError:
            return []
        except OSError:
            return None
        return sorted(name for name in names if name.endswith(MARKER))

    def status(self) -> KillStatus:
        state, fault = self._read()  # before the markers: a trip writes its marker first
        if state is not None and state.get("practice") is True and not self.practice:
            state, fault = None, "a practice switch's folder: not for the gate or live"
        markers = self._markers()
        marked = {str(_from_marker(m, datetime.now(UTC))["trigger"]) for m in markers or []}
        triggers = marked & set(TRIGGERS)
        if state is None:
            return KillStatus(True, fault, triggers=frozenset(triggers))
        if state["halted"]:
            triggers |= _triggers(_current(state["events"]))
            current = _current(state["events"])
            reason = current[-1]["reason"]
            return KillStatus(
                True, reason, state["halt_id"], frozenset(triggers), _is_lifetime(current)
            )
        if markers is None:
            return KillStatus(True, "kill switch folder cannot be read")
        if markers:
            names = ", ".join(sorted(marked))
            return KillStatus(True, f"halt marker: {names}", triggers=frozenset(triggers))
        return KillStatus(False, "", state["halt_id"])

    def restarts(self) -> list[Restart]:
        """Every past restart, oldest first. Empty if the state cannot be read."""
        state, _ = self._read()
        if state is None or (state.get("practice") is True and not self.practice):
            return []  # a drill's restarts must not reset the gate book's peak
        return _past(state["events"])

    def _lock(self) -> FileLock:
        return FileLock(self.path.with_suffix(".lock"), timeout=LOCK_TIMEOUT)

    def _write(self, state: dict[str, Any]) -> None:
        partial = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with partial.open("w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            self.path.with_suffix(".seen").touch()  # a state file gone after this is lost
            _retry(lambda: os.replace(partial, self.path))
        except OSError:
            if partial.exists():
                os.remove(partial)
            raise

    def _append(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        """Add trip events to the halt in force, or start one (lock held)."""
        old, _ = self._read()
        if old is None:
            existed = self.path.exists() or self.path.with_suffix(".seen").exists()
            old = {"events": [], "practice": self.practice and not existed}
            if existed:  # earlier kills are lost: the restart of this halt needs a review
                events = [{**events[0], "history_lost": True}, *events[1:]]
            try:
                if self.path.exists():
                    self.path.with_suffix(".corrupt").write_bytes(self.path.read_bytes())
            except OSError:
                pass  # keeping the bad file is a courtesy; halting is not
        halt_id = old["halt_id"] if old.get("halted") else uuid.uuid4().hex
        state = {
            "version": 1,
            "halted": True,
            "halt_id": halt_id,
            "practice": old.get("practice") is True,
            "events": [*old["events"], *events],
        }
        self._write(state)
        return state

    def _record(self, trips: list[tuple[str, str]], now: datetime) -> None:
        """Markers first, without the lock; then the state file."""
        what = "; ".join(f"{trigger}: {detail}" for trigger, detail in trips)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise KillSwitchError(
                f"DO NOT TRADE: the halt ({what}) could not be saved: {error}"
            ) from error
        events = []
        for trigger, detail in trips:
            name: str | None = _marker_name(trigger, now)
            try:
                _create(self.path.parent / str(name))
            except OSError:
                name = None
            events.append(_event(trigger, f"{trigger}: {detail}", now, name))
        try:
            with self._lock():
                self._append(events)
        except OSError as error:  # filelock.Timeout is one
            if all(event["marker"] for event in events):
                raise KillSwitchError(
                    f"the halt ({what}) could not be saved to the state file: {error}. Its halt "
                    "marker holds it: the switch is halted"
                ) from error
            try:
                _retry(lambda: self.path.unlink(missing_ok=True))  # no file is halted
            except OSError as stuck:
                raise KillSwitchError(
                    f"DO NOT TRADE: the halt ({what}) could not be saved and the old state "
                    f"could not be removed: {stuck}"
                ) from stuck
            raise KillSwitchError(f"the halt ({what}) could not be saved: {error}") from error

    def trip(self, trigger: str, detail: str, *, now: datetime) -> KillStatus:
        _check_aware(now)
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown trigger {trigger!r}")
        self._record([(trigger, detail)], now)
        return self.status()

    def observe(self, seen: Observations, config: RiskConfig, *, now: datetime) -> KillStatus:
        """Record every trigger that fires and is not yet part of the halt. Never clears one."""
        _check_aware(now)
        fired = evaluate(seen, config)
        state, _ = self._read()
        recorded = _triggers(_current(state["events"])) if state and state["halted"] else set()
        if new := [trigger for trigger in fired if trigger not in recorded]:
            self._record([(trigger, ", ".join(fired)) for trigger in new], now)
        return self.status()

    def first_start(self, human: str, journal: Path, *, now: datetime) -> None:
        """Run a switch that has never been used (rules rewrite, fix 14). `journal` is the file
        the order system will keep."""
        if not human.strip():
            raise RestartRefused("a first start needs a named human")

        def start() -> None:
            left = (self.path, *(self.path.with_suffix(s) for s in (".seen", ".corrupt")))
            if any(path.exists() for path in left):
                raise RestartRefused("this switch was already started or halted")
            if (markers := self._markers()) is None or markers:
                raise RestartRefused("a halt marker is present, or the folder cannot be listed")
            _check_no_history(journal)
            event = {
                "kind": FIRST_START,
                "at": now.isoformat(),
                "reason": "",
                "human": human.strip(),
                # a wrong path reads as no history, so the record says which was looked at
                "journal": str(journal.resolve()),
                "journal_existed": journal.exists(),
            }
            self._write(
                {
                    "version": 1,
                    "halted": False,
                    "halt_id": uuid.uuid4().hex,
                    "practice": self.practice,
                    "events": [event],
                }
            )

        self._locked(now, start)

    def restart(
        self,
        human: str,
        post_mortem: Path,
        paper_pass: Path,
        *,
        now: datetime,
        review: Path | None = None,
    ) -> None:
        """Clear the halt, given the documents the module docstring describes."""
        self._locked(now, lambda: self._restart(human, post_mortem, paper_pass, review, now))

    def restart_practice(self, human: str, reason: str, *, now: datetime) -> None:
        """A practice switch's restart: a person and a one-line reason, both kept."""
        if not self.practice:
            raise RestartRefused("only a practice switch restarts without a paper pass")
        if not human.strip() or not reason.strip() or "\n" in reason.strip():
            raise RestartRefused("a practice restart needs a named human and a one-line reason")
        event = {
            "kind": "restart",
            "at": now.isoformat(),
            "reason": "",
            "human": human.strip(),
            "reason_practice": reason.strip(),
        }

        def clear() -> None:
            state, markers = self._halt_in_force(now)
            if state.get("practice") is not True:
                raise RestartRefused("this folder's switch was not made for practice")
            self._clear(state, markers, event)

        self._locked(now, clear)

    def _locked(self, now: datetime, action: Callable[[], None]) -> None:
        _check_aware(now)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock():
                action()
        except OSError as error:
            raise KillSwitchError(f"start or restart failed, still halted: {error}") from error

    def _halt_in_force(self, now: datetime) -> tuple[dict[str, Any], list[str]]:
        """The halted state, with any marker it did not yet hold, and the markers. Refuses a
        switch that is not halted, or whose halt was only now recorded."""
        markers = self._markers()
        if markers is None:
            raise OSError(f"cannot list {self.path.parent}")
        state, fault = self._read()
        halted = state is not None and state["halted"]
        if state is not None and not halted and not markers:
            raise RestartRefused("the switch is not halted")
        known = (
            {e.get("marker") for e in _current(state["events"])}
            if state is not None and halted
            else set()
        )
        missed = [_from_marker(name, now) for name in markers if name not in known]
        if state is None:
            missed.insert(0, _event(None, fault, now, None))
        if missed:
            state = self._append(missed)
        assert state is not None  # read, or just written
        current = _current(state["events"])
        if not halted:
            raise RestartRefused(
                f"{fault or 'halt marker found'}: recorded as halt {state['halt_id']}, triggers "
                f"{sorted(_triggers(current))}. Cite them in the post-mortem and the paper pass, "
                "then restart again"
            )
        return state, markers

    def _restart(
        self,
        human: str,
        post_mortem: Path,
        paper_pass: Path,
        review: Path | None,
        now: datetime,
    ) -> None:
        state, markers = self._halt_in_force(now)
        if state.get("practice") is True and not self.practice:
            raise RestartRefused("this folder is a practice switch's: not for the gate or live")
        current = _current(state["events"])
        halt_id, triggers = state["halt_id"], _triggers(current)
        if not isinstance(human, str) or not human.strip():
            raise RestartRefused("a restart needs a named human")
        report = _read_document("post_mortem", post_mortem, halt_id)
        if missing := sorted(t for t in triggers if t.encode() not in report):
            raise RestartRefused(f"the post_mortem does not cover: {missing}")
        result = _read_document("paper_pass", paper_pass, halt_id)
        latest = max(datetime.fromisoformat(e["at"]) for e in current)
        _check_paper_pass(result, halt_id, triggers, latest, now)
        if report == result:
            raise RestartRefused("the post-mortem and the paper pass are the same file")
        signed = self._review(state, triggers, human.strip(), review, {report, result})
        event = {
            "kind": "restart",
            "at": now.isoformat(),
            "reason": "",
            "human": human.strip(),
            "post_mortem_sha256": hashlib.sha256(report).hexdigest(),
            "paper_pass_sha256": hashlib.sha256(result).hexdigest(),
            **signed,
        }
        self._clear(state, markers, event)

    def _review(
        self,
        state: dict[str, Any],
        triggers: set[str],
        human: str,
        review: Path | None,
        others: set[bytes],
    ) -> dict[str, str]:
        """The signed review's record, if this restart needs one (rules rewrite)."""
        current = _current(state["events"])
        killed = _first_trip(current, current[0])
        again = bool(triggers) and any(
            r.triggers and killed - r.halted_at <= REVIEW_WINDOW for r in _past(state["events"])
        )
        lifetime = _is_lifetime(current)
        lost = any(e.get("history_lost") for e in current)
        if not (again or lifetime or lost):
            return {}
        why = "a lifetime halt" if lifetime else "a second kill within 12 months"
        if lost and not (again or lifetime):
            why = "a halt whose history was lost"
        if review is None:
            raise RestartRefused(f"{why} needs a signed review")
        content = _read_document("review", review, state["halt_id"])
        if content in others:
            raise RestartRefused("the review is the same file as another document")
        lines = [line.strip() for line in content.decode("utf-8", errors="replace").splitlines()]
        if f"Signed: {human}" not in lines:
            raise RestartRefused(f"the review has no line 'Signed: {human}'")
        return {"review_sha256": hashlib.sha256(content).hexdigest()}

    def _clear(self, state: dict[str, Any], markers: list[str], event: dict[str, str]) -> None:
        """Write the restart and remove the markers the documents were checked against (lock
        held). A marker made since stays, and keeps the switch halted."""
        self._write({**state, "halted": False, "events": [*state["events"], event]})
        for name in markers:
            marker = self.path.parent / name
            _retry(lambda marker=marker: marker.unlink(missing_ok=True))  # type: ignore[misc]
