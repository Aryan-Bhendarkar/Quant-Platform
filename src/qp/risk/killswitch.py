"""PROTECTED. The kill switch: five triggers and a halt that survives restarts.

State lives in one JSON file, replaced atomically. No file, or one that cannot be read, is HALTED.
The only way to a running state is `restart`, which needs a named human, a post-mortem and a paper
pass that both cite the id of this halt. Code cannot prove a human wrote them; it can only refuse
to start without them, and records their hashes.

There is no initialiser: the very first run is halted too, and is started by the same `restart`.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from filelock import FileLock

from qp.risk.config import TRIGGERS, RiskConfig

if TYPE_CHECKING:
    from qp.risk.gate import Order, Position

STATE_FILE = "kill_switch.json"
LOCK_TIMEOUT = 30


class KillSwitchError(Exception):
    """The halt could not be saved. The caller must stop and alert."""


class RestartRefused(Exception):  # noqa: N818 - a refusal, not a fault
    """A restart condition is missing: the switch stays halted."""


@dataclass(frozen=True)
class KillStatus:
    halted: bool
    reason: str
    halt_id: str | None = None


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
        "order_errors": errors is None or errors >= config.orders.max_order_errors_before_halt,
        "stale_data": pending is None or pending > config.data.max_pending_sessions_to_catch_up,
        "manual": seen.manual,
    }
    return tuple(name for name in TRIGGERS if fired[name])


@dataclass(frozen=True)
class FirePlan:
    """What `on_fire` asks of execution. Prices are not chosen here."""

    cancel: tuple[Order, ...]
    sell: dict[str, int]
    buy: str  # the safe ETF, with the cash available, through the gate as a `kill_switch` order
    stop_strategies: bool
    alert: str


def fire_plan(
    config: RiskConfig, holdings: Mapping[str, Position], open_orders: Sequence[Order]
) -> FirePlan:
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


def _valid(state: Any) -> bool:
    """A state file is trusted only if whole, and running only if its last event is a restart."""
    try:
        if state["version"] != 1 or not isinstance(state["halted"], bool):
            return False
        if not isinstance(state["halt_id"], str) or not isinstance(state["events"], list):
            return False
        if state["halted"]:
            return bool(state["events"]) and isinstance(state["events"][-1]["reason"], str)
        last = state["events"][-1]
        return last["kind"] == "restart" and all(
            isinstance(last[key], str) and last[key]
            for key in ("human", "post_mortem_sha256", "paper_pass_sha256")
        )
    except (KeyError, IndexError, TypeError):
        return False


class KillSwitch:
    def __init__(self, folder: Path) -> None:
        self.path = folder / STATE_FILE

    def _read(self) -> tuple[dict[str, Any] | None, str]:
        try:
            state = json.loads(self.path.read_bytes().decode("utf-8"))
        except FileNotFoundError:
            return None, "no kill switch state"
        except (OSError, ValueError):
            state = None
        if not _valid(state):
            return None, "kill switch state is unreadable"
        return state, ""

    def status(self) -> KillStatus:
        state, fault = self._read()
        if state is None:
            return KillStatus(True, fault)
        reason = state["events"][-1]["reason"] if state["halted"] else ""
        return KillStatus(state["halted"], reason, state["halt_id"])

    def _lock(self) -> FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return FileLock(self.path.with_suffix(".lock"), timeout=LOCK_TIMEOUT)

    def _write(self, state: dict[str, Any]) -> None:
        partial = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with partial.open("w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(partial, self.path)
        except OSError:
            if partial.exists():
                os.remove(partial)
            raise

    def _halt(self, reason: str, now: datetime) -> dict[str, Any]:
        """Save a halt (lock held). If it cannot be saved, remove the file: no file is halted."""
        old, _ = self._read()
        if old is None:
            old = {"events": []}
            try:
                if self.path.exists():
                    self.path.with_suffix(".corrupt").write_bytes(self.path.read_bytes())
            except OSError:
                pass  # keeping the bad file is a courtesy; halting is not
        halt_id = old["halt_id"] if old.get("halted") else uuid.uuid4().hex
        event = {"kind": "trip", "at": now.isoformat(), "reason": reason}
        state = {
            "version": 1,
            "halted": True,
            "halt_id": halt_id,
            "events": [*old["events"], event],
        }
        try:
            self._write(state)
        except OSError as error:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as stuck:
                raise KillSwitchError(
                    f"DO NOT TRADE: the halt ({reason}) could not be saved and the old state "
                    f"could not be removed: {stuck}"
                ) from stuck
            raise KillSwitchError(f"the halt ({reason}) could not be saved: {error}") from error
        return state

    def trip(self, trigger: str, detail: str, *, now: datetime) -> KillStatus:
        _check_aware(now)
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown trigger {trigger!r}")
        with self._lock():
            state = self._halt(f"{trigger}: {detail}", now)
        return KillStatus(True, f"{trigger}: {detail}", state["halt_id"])

    def observe(self, seen: Observations, config: RiskConfig, *, now: datetime) -> KillStatus:
        """Trip if a trigger fires. Never clears a halt."""
        fired = evaluate(seen, config)
        status = self.status()
        if fired and not (status.halted and status.halt_id):
            return self.trip(fired[0], ", ".join(fired), now=now)
        return status

    def restart(self, human: str, post_mortem: Path, paper_pass: Path, *, now: datetime) -> None:
        """Clear the halt. Each document is a non-empty file that contains the halt id."""
        _check_aware(now)
        with self._lock():
            state, fault = self._read()
            if state is None:
                state = self._halt(fault, now)
                raise RestartRefused(
                    f"{fault}: recorded as halt {state['halt_id']}. Cite that id in the "
                    "post-mortem and the paper pass, then restart again"
                )
            if not state["halted"]:
                raise RestartRefused("the switch is not halted")
            if not isinstance(human, str) or not human.strip():
                raise RestartRefused("a restart needs a named human")
            halt_id = state["halt_id"]
            hashes = {}
            for name, path in (("post_mortem", post_mortem), ("paper_pass", paper_pass)):
                try:
                    content = path.read_bytes()
                except OSError as error:
                    raise RestartRefused(f"no {name}: {error}") from error
                if halt_id.encode() not in content:
                    raise RestartRefused(f"the {name} does not cite halt {halt_id}")
                hashes[f"{name}_sha256"] = hashlib.sha256(content).hexdigest()
            if hashes["post_mortem_sha256"] == hashes["paper_pass_sha256"]:
                raise RestartRefused("the post-mortem and the paper pass are the same file")
            event = {
                "kind": "restart",
                "at": now.isoformat(),
                "reason": "",
                "human": human.strip(),
                **hashes,
            }
            self._write({**state, "halted": False, "events": [*state["events"], event]})
