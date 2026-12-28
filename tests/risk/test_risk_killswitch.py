"""The kill switch: five triggers, a halt that survives restarts, a guarded way back."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from qp.risk import killswitch
from qp.risk.config import parse
from qp.risk.gate import Order, Position
from qp.risk.killswitch import (
    KillSwitch,
    KillSwitchError,
    Observations,
    RestartRefused,
    evaluate,
    fire_plan,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = parse((ROOT / "config" / "risk_limits.yaml").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 24, 14, 0, tzinfo=UTC)
CLEAN = Observations(drawdown=Decimal("0.01"), reconciled=True, order_errors=0, pending_sessions=0)


def observed(**changes: Any) -> Observations:
    return Observations(**{**CLEAN.__dict__, **changes})


@pytest.mark.parametrize(
    ("changes", "trigger"),
    [
        ({"drawdown": Decimal("0.20")}, "drawdown_ladder"),
        ({"reconciled": False}, "reconciliation_mismatch"),
        ({"reconciled": None}, "reconciliation_mismatch"),
        ({"order_errors": 3}, "order_errors"),
        ({"order_errors": None}, "order_errors"),
        ({"pending_sessions": 6}, "stale_data"),
        ({"pending_sessions": None}, "stale_data"),
        ({"manual": True}, "manual"),
    ],
)
def test_each_trigger(changes: dict[str, Any], trigger: str) -> None:
    assert evaluate(observed(**changes), CONFIG) == (trigger,)


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"drawdown": Decimal("0.1999")},
        {"drawdown": None},
        {"order_errors": 2},
        {"pending_sessions": 5},
    ],
)
def test_no_trigger(changes: dict[str, Any]) -> None:
    assert evaluate(observed(**changes), CONFIG) == ()


def documents(tmp_path: Path, halt_id: str | None) -> tuple[Path, Path]:
    post_mortem, paper = tmp_path / "post_mortem.md", tmp_path / "paper_pass.md"
    post_mortem.write_text(f"Halt {halt_id}: what happened", encoding="utf-8")
    paper.write_text(f"Halt {halt_id}: paper run passed", encoding="utf-8")
    return post_mortem, paper


def started(tmp_path: Path) -> KillSwitch:
    """A switch a person has cleared once (the only way to get a clear one)."""
    switch = KillSwitch(tmp_path / "state")
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", tmp_path / "x", tmp_path / "y", now=NOW)
    post_mortem, paper = documents(tmp_path, switch.status().halt_id)
    switch.restart("Aryan", post_mortem, paper, now=NOW)
    assert not switch.status().halted
    return switch


def test_a_missing_state_file_is_halted(tmp_path: Path) -> None:
    status = KillSwitch(tmp_path).status()
    assert status.halted and status.reason == "no kill switch state"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"[]",
        b"\xff\xfe",
        b'{"halted": false}',
        b'{"version": 1, "halted": false, "halt_id": "a", "events": []}',
        b'{"version": 1, "halted": "no", "halt_id": "a", "events": []}',
        b'{"version": 1, "halted": false, "halt_id": "a", "events": [{"kind": "trip", "at": "x"}]}',
        b'{"version": 2, "halted": true, "halt_id": "a", "events": []}',
        b'{"version": 1, "halted": true, "halt_id": 7, "events": [{"reason": "x"}]}',
        b'{"version": 1, "halted": true, "halt_id": "a", "events": []}',
    ],
)
def test_a_corrupt_state_file_is_halted(tmp_path: Path, content: bytes) -> None:
    switch = started(tmp_path)
    switch.path.write_bytes(content)
    status = switch.status()
    assert status.halted and status.reason == "kill switch state is unreadable"


def test_a_trip_survives_a_process_restart(tmp_path: Path) -> None:
    started(tmp_path)
    KillSwitch(tmp_path / "state").trip("manual", "button", now=NOW)
    status = KillSwitch(tmp_path / "state").status()
    assert status.halted and status.reason == "manual: button" and status.halt_id


def test_observe_trips_on_a_trigger_and_stays_halted_when_it_clears(tmp_path: Path) -> None:
    switch = started(tmp_path)
    assert not switch.observe(CLEAN, CONFIG, now=NOW).halted
    assert switch.observe(observed(order_errors=3), CONFIG, now=NOW).halted
    assert switch.observe(CLEAN, CONFIG, now=NOW).halted


def test_observe_does_not_grow_the_file_every_night(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.observe(observed(order_errors=3), CONFIG, now=NOW)
    size = switch.path.stat().st_size
    switch.observe(observed(order_errors=3), CONFIG, now=NOW)
    assert switch.path.stat().st_size == size


def test_a_second_trigger_keeps_the_halt_id(tmp_path: Path) -> None:
    switch = started(tmp_path)
    first = switch.trip("manual", "a", now=NOW).halt_id
    assert switch.trip("stale_data", "b", now=NOW).halt_id == first


def test_an_unknown_trigger_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown trigger"):
        KillSwitch(tmp_path).trip("boredom", "", now=NOW)


def test_a_trip_over_a_corrupt_file_keeps_the_old_file(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.path.write_text("garbage", encoding="utf-8")
    assert switch.trip("manual", "x", now=NOW).halted
    assert switch.path.with_suffix(".corrupt").read_text(encoding="utf-8") == "garbage"


def test_a_trip_that_cannot_be_written_leaves_the_switch_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)

    def full(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(killswitch.os, "replace", full)
    with pytest.raises(KillSwitchError, match="could not be saved"):
        switch.trip("manual", "x", now=NOW)
    assert switch.status().halted
    assert not list(switch.path.parent.glob("*.tmp"))


def test_a_trip_that_can_neither_write_nor_remove_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)

    def full(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(killswitch.os, "replace", full)
    monkeypatch.setattr(Path, "unlink", full)
    with pytest.raises(KillSwitchError, match="DO NOT TRADE"):
        switch.trip("manual", "x", now=NOW)


def test_a_temporary_file_that_cannot_be_opened_leaves_the_switch_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)

    def refused(*args: object, **kwargs: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(Path, "open", refused)
    with pytest.raises(KillSwitchError, match="could not be saved"):
        switch.trip("manual", "x", now=NOW)
    assert not switch.path.exists() and switch.status().halted


def test_a_bad_file_that_cannot_be_copied_does_not_stop_the_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    switch.path.write_text("garbage", encoding="utf-8")

    def refused(*args: object, **kwargs: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(Path, "write_bytes", refused)
    assert switch.trip("manual", "x", now=NOW).halted
    assert switch.status().reason == "manual: x"


def tripped(tmp_path: Path) -> tuple[KillSwitch, Path, Path]:
    switch = started(tmp_path)
    halt_id = switch.trip("manual", "x", now=NOW).halt_id
    post_mortem, paper = documents(tmp_path, halt_id)
    return switch, post_mortem, paper


def test_restart_with_all_three_conditions(tmp_path: Path) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    switch.restart("Aryan", post_mortem, paper, now=NOW)
    assert not KillSwitch(tmp_path / "state").status().halted
    record = json.loads(switch.path.read_text(encoding="utf-8"))["events"][-1]
    assert record["human"] == "Aryan" and len(record["post_mortem_sha256"]) == 64


@pytest.mark.parametrize(
    "break_it",
    [
        "no_human",
        "blank_human",
        "no_post_mortem",
        "no_paper",
        "empty_post_mortem",
        "old_post_mortem",
        "old_paper",
        "same_file",
    ],
)
def test_restart_missing_a_condition_stays_halted(tmp_path: Path, break_it: str) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    human: Any = "Aryan"
    if break_it == "no_human":
        human = None
    elif break_it == "blank_human":
        human = "  "
    elif break_it == "no_post_mortem":
        post_mortem.unlink()
    elif break_it == "no_paper":
        paper.unlink()
    elif break_it == "empty_post_mortem":
        post_mortem.write_text("", encoding="utf-8")
    elif break_it == "old_post_mortem":
        post_mortem.write_text("Halt 123: an earlier one", encoding="utf-8")
    elif break_it == "old_paper":
        paper.write_text("Halt 123: an earlier one", encoding="utf-8")
    else:
        paper = post_mortem
    with pytest.raises(RestartRefused):
        switch.restart(human, post_mortem, paper, now=NOW)
    assert switch.status().halted


def test_restart_when_not_halted_is_refused(tmp_path: Path) -> None:
    switch = started(tmp_path)
    with pytest.raises(RestartRefused, match="not halted"):
        switch.restart("Aryan", tmp_path / "a", tmp_path / "b", now=NOW)


def test_there_is_no_other_way_to_clear() -> None:
    public = {name for name in vars(KillSwitch) if not name.startswith("_")}
    assert public == {"status", "trip", "observe", "restart"}


def test_times_must_be_aware(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone"):
        KillSwitch(tmp_path).trip("manual", "x", now=NOW.replace(tzinfo=None))


def test_the_fire_plan_cancels_sells_and_moves_to_the_safe_etf() -> None:
    holdings = {
        "ABC": Position(10, None),
        "LIQUIDBEES": Position(3, None),
        "OLD": Position(0, None),
    }
    orders = (Order("XYZ", "buy", 1, Decimal(10)),)
    plan = fire_plan(CONFIG, holdings, orders)
    assert plan.cancel == orders
    assert plan.sell == {"ABC": 10}
    assert plan.buy == "LIQUIDBEES"
    assert plan.stop_strategies and "ABC" in plan.alert
