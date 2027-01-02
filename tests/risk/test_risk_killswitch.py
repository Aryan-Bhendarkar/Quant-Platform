"""The kill switch: five triggers, a halt that survives restarts, a guarded way back."""

from __future__ import annotations

import json
import sys
import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from filelock import FileLock

from qp.execution.journal import Journal, OrderRecord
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
        ({"order_errors": -1}, "order_errors"),
        ({"pending_sessions": -1}, "stale_data"),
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


LATER = NOW + timedelta(days=2)


def pass_result(halt_id: str | None, covered: tuple[str, ...], **changes: Any) -> str:
    record = {
        "result": "pass",
        "halt_id": halt_id,
        "completed_at": (NOW + timedelta(days=1)).isoformat(),
        "triggers": list(covered),
        "reconciled": True,
    }
    return json.dumps({**record, **changes})


def documents(
    tmp_path: Path, halt_id: str | None, triggers: tuple[str, ...] = ()
) -> tuple[Path, Path]:
    post_mortem, paper = tmp_path / "post_mortem.md", tmp_path / "paper_pass.json"
    text = f"Halt {halt_id} ({', '.join(triggers)}): what happened"
    post_mortem.write_text(text, encoding="utf-8")
    paper.write_text(pass_result(halt_id, triggers), encoding="utf-8")
    return post_mortem, paper


def started(tmp_path: Path) -> KillSwitch:
    """A switch a person has cleared once (the only way to get a clear one)."""
    switch = KillSwitch(tmp_path / "state")
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", tmp_path / "x", tmp_path / "y", now=NOW)
    post_mortem, paper = documents(tmp_path, switch.status().halt_id)
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert not switch.status().halted
    return switch


def markers(switch: KillSwitch) -> list[Path]:
    return sorted(switch.path.parent.glob("*.marker"))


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
        b'{"version": 1, "halted": true, "halt_id": "a", "events": [{"reason": "x"}]}',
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


def fail(*args: object, **kwargs: object) -> None:
    raise OSError("disk full")


def test_a_trip_that_cannot_be_written_leaves_the_switch_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch.os, "replace", fail)
    with pytest.raises(KillSwitchError, match="could not be saved"):
        switch.trip("manual", "x", now=NOW)
    assert switch.status() == KillSwitch(switch.path.parent).status()
    assert switch.status().halted and markers(switch)
    assert not list(switch.path.parent.glob("*.tmp"))


def test_an_open_handle_on_the_state_file_cannot_lose_a_halt(tmp_path: Path) -> None:
    switch = started(tmp_path)
    with switch.path.open("rb"):
        if sys.platform == "win32":  # the replace is refused there, and only there
            with pytest.raises(KillSwitchError, match="halt marker"):
                switch.trip("manual", "x", now=NOW)
        else:
            switch.trip("manual", "x", now=NOW)
        assert switch.status().halted
    assert KillSwitch(switch.path.parent).status().halted


def test_a_handle_closed_in_time_is_waited_for(tmp_path: Path) -> None:
    switch = started(tmp_path)
    handle = switch.path.open("rb")
    timer = threading.Timer(0.15, handle.close)
    timer.start()
    try:
        assert switch.trip("manual", "x", now=NOW).halted
    finally:
        timer.join()
    assert json.loads(switch.path.read_text(encoding="utf-8"))["halted"] is True


def test_a_held_lock_cannot_lose_a_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch, "LOCK_TIMEOUT", 0.1)
    with FileLock(switch.path.with_suffix(".lock")):
        with pytest.raises(KillSwitchError, match="halt marker"):
            switch.trip("manual", "x", now=NOW)
        status = switch.status()
        assert status.halted and status.reason == "halt marker: manual"
    assert json.loads(switch.path.read_text(encoding="utf-8"))["halted"] is False
    assert KillSwitch(switch.path.parent).status().halted


def test_a_folder_that_cannot_be_made_is_a_kill_switch_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x", encoding="utf-8")
    switch = KillSwitch(tmp_path / "file" / "state")
    with pytest.raises(KillSwitchError, match="DO NOT TRADE"):
        switch.trip("manual", "x", now=NOW)
    with pytest.raises(KillSwitchError):
        switch.restart("Aryan", tmp_path, tmp_path, now=NOW)
    assert switch.status().halted


def test_a_marker_that_cannot_be_written_still_halts_through_the_state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch, "_create", fail)
    assert switch.trip("manual", "x", now=NOW).halted
    assert switch.status().halted and not markers(switch)


def test_with_no_marker_and_no_write_the_old_state_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch, "_create", fail)
    monkeypatch.setattr(killswitch.os, "replace", fail)
    with pytest.raises(KillSwitchError, match="could not be saved"):
        switch.trip("manual", "x", now=NOW)
    assert not switch.path.exists() and switch.status().halted


def test_when_nothing_can_be_saved_the_error_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch, "_create", fail)
    monkeypatch.setattr(killswitch.os, "replace", fail)
    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.raises(KillSwitchError, match="DO NOT TRADE"):
        switch.trip("manual", "x", now=NOW)


def test_a_folder_that_cannot_be_listed_is_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(killswitch.os, "listdir", fail)
    assert switch.status().halted


def test_a_temporary_file_that_cannot_be_opened_leaves_the_switch_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(KillSwitchError):
        switch.trip("manual", "x", now=NOW)
    assert switch.status().halted


def test_a_bad_file_that_cannot_be_copied_does_not_stop_the_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    switch.path.write_text("garbage", encoding="utf-8")
    monkeypatch.setattr(Path, "write_bytes", fail)
    assert switch.trip("manual", "x", now=NOW).halted
    assert switch.status().reason == "manual: x"


def test_each_new_trigger_during_a_halt_is_recorded(tmp_path: Path) -> None:
    switch = started(tmp_path)
    first = switch.observe(observed(order_errors=3), CONFIG, now=NOW)
    second = switch.observe(observed(order_errors=3, reconciled=False), CONFIG, now=NOW)
    assert second.halt_id == first.halt_id
    events = json.loads(switch.path.read_text(encoding="utf-8"))["events"]
    assert [e.get("trigger") for e in events[-2:]] == ["order_errors", "reconciliation_mismatch"]
    size = switch.path.stat().st_size
    switch.observe(observed(order_errors=3, reconciled=False), CONFIG, now=NOW)
    assert switch.path.stat().st_size == size and len(markers(switch)) == 2


def test_two_triggers_at_once_are_both_recorded(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.observe(observed(manual=True, pending_sessions=9), CONFIG, now=NOW)
    events = json.loads(switch.path.read_text(encoding="utf-8"))["events"]
    assert {e.get("trigger") for e in events[-2:]} == {"stale_data", "manual"}


def tripped(tmp_path: Path) -> tuple[KillSwitch, Path, Path]:
    switch = started(tmp_path)
    halt_id = switch.trip("manual", "x", now=NOW).halt_id
    post_mortem, paper = documents(tmp_path, halt_id, ("manual",))
    return switch, post_mortem, paper


def test_restart_with_all_three_conditions(tmp_path: Path) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert not KillSwitch(tmp_path / "state").status().halted
    assert not markers(switch)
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
        post_mortem.write_text("Halt 123 (manual): an earlier one", encoding="utf-8")
    elif break_it == "old_paper":
        paper.write_text(pass_result("123", ("manual",)), encoding="utf-8")
    else:
        post_mortem = paper
    with pytest.raises(RestartRefused):
        switch.restart(human, post_mortem, paper, now=LATER)
    assert switch.status().halted


@pytest.mark.parametrize(
    "changes",
    [
        {"result": "fail"},
        {"result": "PAPER RUN FAILED"},
        {"result": True},
        {"completed_at": NOW.isoformat()},
        {"completed_at": (NOW - timedelta(days=1)).isoformat()},
        {"completed_at": (LATER + timedelta(days=1)).isoformat()},
        {"completed_at": "2026-12-25T10:00:00"},
        {"completed_at": "tomorrow"},
        {"completed_at": None},
        {"triggers": []},
        {"triggers": "manual"},
    ],
)
def test_only_a_structured_pass_after_the_halt_restarts(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    halt_id = switch.status().halt_id
    paper.write_text(pass_result(halt_id, ("manual",), **changes), encoding="utf-8")
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert switch.status().halted


@pytest.mark.parametrize("content", ["PAPER RUN FAILED {id} manual", "[1]", "{{}}", ""])
def test_free_text_is_not_a_paper_pass(tmp_path: Path, content: str) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    paper.write_text(content.format(id=switch.status().halt_id), encoding="utf-8")
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", post_mortem, paper, now=LATER)


def test_restart_documents_must_cover_every_trigger(tmp_path: Path) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    halt_id = switch.trip("stale_data", "later", now=NOW).halt_id
    with pytest.raises(RestartRefused, match="stale_data"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    post_mortem, _ = documents(tmp_path, halt_id, ("manual", "stale_data"))
    paper.write_text(pass_result(halt_id, ("manual",)), encoding="utf-8")
    with pytest.raises(RestartRefused, match="stale_data"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    post_mortem, paper = documents(tmp_path, halt_id, ("manual", "stale_data"))
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert not switch.status().halted


def test_a_marker_the_state_missed_is_taken_into_the_next_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    with monkeypatch.context() as broken:
        broken.setattr(killswitch.os, "replace", fail)
        with pytest.raises(KillSwitchError):
            switch.trip("order_errors", "x", now=NOW)
    post_mortem, paper = documents(tmp_path, "any", ("order_errors",))
    with pytest.raises(RestartRefused, match="order_errors"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    halt_id = switch.status().halt_id
    post_mortem, paper = documents(tmp_path, halt_id, ("order_errors",))
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert not switch.status().halted


def test_a_marker_added_to_a_recorded_halt_must_be_covered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    with monkeypatch.context() as broken:
        broken.setattr(killswitch.os, "replace", fail)
        with pytest.raises(KillSwitchError):
            switch.trip("stale_data", "x", now=NOW)
    with pytest.raises(RestartRefused, match="stale_data"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert switch.status().halted


@pytest.mark.parametrize("name", ["junk.marker", "halt--boredom--1--x.marker"])
def test_a_marker_nobody_recognises_halts_and_can_be_cleared(tmp_path: Path, name: str) -> None:
    switch = started(tmp_path)
    (switch.path.parent / name).write_bytes(b"")
    assert switch.status().halted
    post_mortem, paper = documents(tmp_path, "any")
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", post_mortem, paper, now=NOW)
    post_mortem, paper = documents(tmp_path, switch.status().halt_id)
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert not switch.status().halted


def test_a_marker_that_cannot_be_removed_keeps_the_switch_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.raises(KillSwitchError, match="still halted"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert switch.status().halted


def test_a_restart_that_cannot_list_the_markers_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    with monkeypatch.context() as broken:
        broken.setattr(killswitch.os, "listdir", fail)
        with pytest.raises(KillSwitchError, match="still halted"):
            switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert switch.status().halted


def test_a_restart_that_cannot_be_saved_stays_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    monkeypatch.setattr(killswitch.os, "replace", fail)
    with pytest.raises(KillSwitchError):
        switch.restart("Aryan", post_mortem, paper, now=LATER)
    assert switch.status().halted


def test_restart_when_not_halted_is_refused(tmp_path: Path) -> None:
    switch = started(tmp_path)
    with pytest.raises(RestartRefused, match="not halted"):
        switch.restart("Aryan", tmp_path / "a", tmp_path / "b", now=NOW)


def test_there_is_no_other_way_to_clear() -> None:
    public = {name for name in vars(KillSwitch) if not name.startswith("_")}
    # `restart_practice` refuses unless the switch was made for practice; `restarts` only reads;
    # `first_start` (rules rewrite, fix 14) refuses unless the switch was never used
    assert public == {
        "status", "trip", "observe", "restart", "restarts", "restart_practice", "first_start",
    }  # fmt: skip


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
    plan = fire_plan(CONFIG, holdings, orders, frozenset({"manual"}))
    assert plan.cancel == orders
    assert plan.sell == {"ABC": 10}
    assert plan.buy == "LIQUIDBEES"
    assert plan.stop_strategies and "ABC" in plan.alert


@pytest.mark.parametrize(
    "triggers", [(), ("stale_data",), ("reconciliation_mismatch", "order_errors")]
)
def test_the_fire_plan_of_a_freeze_only_cancels(triggers: tuple[str, ...]) -> None:
    holdings = {"ABC": Position(10, None)}
    orders = (Order("XYZ", "buy", 1, Decimal(10)),)
    plan = fire_plan(CONFIG, holdings, orders, frozenset(triggers))
    assert plan.cancel == orders and plan.sell == {} and plan.buy is None


def test_the_status_names_every_trigger_of_the_halt(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    switch.trip("stale_data", "x", now=NOW)
    switch.trip("drawdown_ladder", "y", now=NOW)
    assert {"stale_data", "drawdown_ladder"} <= switch.status().triggers


# --- restarts: reconciled pass, second kill, lifetime halt, practice (rules rewrite) ------------


def signed(tmp_path: Path, halt_id: str | None, human: str = "Aryan") -> Path:
    review = tmp_path / "review.md"
    review.write_text(f"Halt {halt_id}: reviewed.\nSigned: {human}\n", encoding="utf-8")
    return review


def test_a_pass_that_did_not_end_reconciled_is_refused(tmp_path: Path) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    halt_id = switch.status().halt_id
    paper.write_text(pass_result(halt_id, ("manual",), reconciled=False), encoding="utf-8")
    with pytest.raises(RestartRefused, match="reconciled"):
        switch.restart("Aryan", post_mortem, paper, now=LATER)


@pytest.mark.parametrize(("days", "needed"), [(100, True), (400, False)])
def test_a_second_kill_within_a_year_needs_a_signed_review(
    tmp_path: Path, days: int, needed: bool
) -> None:
    switch, post_mortem, paper = tripped(tmp_path)
    switch.restart("Aryan", post_mortem, paper, now=LATER)
    at = LATER + timedelta(days=days)
    switch.trip("manual", "again", now=at)
    halt_id = switch.status().halt_id
    post_mortem, paper = documents(tmp_path, halt_id, ("manual",))
    paper.write_text(
        pass_result(halt_id, ("manual",), completed_at=(at + timedelta(hours=1)).isoformat()),
        encoding="utf-8",
    )
    when = at + timedelta(days=1)
    if needed:
        with pytest.raises(RestartRefused, match="review"):
            switch.restart("Aryan", post_mortem, paper, now=when)
        with pytest.raises(RestartRefused, match="review"):  # not signed by this person
            switch.restart(
                "Aryan", post_mortem, paper, now=when, review=signed(tmp_path, halt_id, "x")
            )
        switch.restart("Aryan", post_mortem, paper, now=when, review=signed(tmp_path, halt_id))
    else:
        switch.restart("Aryan", post_mortem, paper, now=when)
    assert not switch.status().halted
    assert [r.reviewed for r in switch.restarts()][-1] is needed


def test_a_lifetime_halt_needs_a_signed_review_and_is_remembered(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.trip("drawdown_ladder", "lifetime: 36% below", now=LATER)
    status = switch.status()
    assert status.lifetime and status.triggers == {"drawdown_ladder"}
    post_mortem, paper = documents(tmp_path, status.halt_id, ("drawdown_ladder",))
    done = (LATER + timedelta(hours=1)).isoformat()
    paper.write_text(
        pass_result(status.halt_id, ("drawdown_ladder",), completed_at=done), encoding="utf-8"
    )
    when = LATER + timedelta(days=1)
    with pytest.raises(RestartRefused, match="review"):
        switch.restart("Aryan", post_mortem, paper, now=when)
    switch.restart("Aryan", post_mortem, paper, now=when, review=signed(tmp_path, status.halt_id))
    last = switch.restarts()[-1]
    assert last.lifetime and "drawdown_ladder" in last.triggers


def test_a_practice_switch_restarts_with_a_person_and_a_reason(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path, practice=True)
    switch.trip("manual", "drill", now=NOW)
    for human, reason in (("", "why"), ("Aryan", " ")):
        with pytest.raises(RestartRefused):
            switch.restart_practice(human, reason, now=LATER)
    switch.restart_practice("Aryan", "tried the drill", now=LATER)
    assert not switch.status().halted
    assert KillSwitch(tmp_path).status().halted  # the gate and live switch do not accept it


def test_the_practice_restart_is_refused_outside_practice(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    switch.trip("manual", "x", now=NOW)
    with pytest.raises(RestartRefused):
        switch.restart_practice("Aryan", "no", now=LATER)


def manual_halt(tmp_path: Path, switch: KillSwitch, at: datetime) -> tuple[str | None, Path, Path]:
    switch.trip("manual", "x", now=at)
    halt_id = switch.status().halt_id
    post_mortem, paper = documents(tmp_path, halt_id, ("manual",))
    done = (at + timedelta(hours=1)).isoformat()
    paper.write_text(pass_result(halt_id, ("manual",), completed_at=done), encoding="utf-8")
    return halt_id, post_mortem, paper


def test_the_year_runs_from_kill_to_kill_not_to_the_late_restart(tmp_path: Path) -> None:
    switch = started(tmp_path)
    _, post_mortem, paper = manual_halt(tmp_path, switch, LATER)
    switch.restart("Aryan", post_mortem, paper, now=LATER + timedelta(days=1))
    again = LATER + timedelta(days=360)
    _, post_mortem, paper = manual_halt(tmp_path, switch, again)
    with pytest.raises(RestartRefused, match="review"):
        switch.restart("Aryan", post_mortem, paper, now=again + timedelta(days=30))


def test_a_halt_tripped_while_restarting_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = started(tmp_path)
    _, post_mortem, paper = manual_halt(tmp_path, switch, LATER)
    real = switch._review

    def late(*args: Any) -> Any:
        other = switch.path.parent / f"halt--stale_data--{int(LATER.timestamp() * 1e6)}--x.marker"
        other.write_bytes(b"")
        return real(*args)

    monkeypatch.setattr(switch, "_review", late)
    switch.restart("Aryan", post_mortem, paper, now=LATER + timedelta(days=1))
    status = switch.status()
    assert status.halted and "stale_data" in status.triggers


def test_a_practice_switch_cannot_clear_a_gate_folder(tmp_path: Path) -> None:
    KillSwitch(tmp_path).trip("drawdown_ladder", "lifetime: x", now=NOW)
    with pytest.raises(RestartRefused, match="practice"):
        KillSwitch(tmp_path, practice=True).restart_practice("Aryan", "no", now=LATER)
    assert KillSwitch(tmp_path).status().lifetime


def test_a_restart_after_the_history_was_lost_needs_a_review(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.path.write_text("not json", encoding="utf-8")
    _, post_mortem, paper = manual_halt(tmp_path, switch, LATER)
    with pytest.raises(RestartRefused, match="review"):
        switch.restart("Aryan", post_mortem, paper, now=LATER + timedelta(days=1))


def test_the_post_mortem_is_not_its_own_review(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.trip("drawdown_ladder", "lifetime: x", now=LATER)
    halt_id = switch.status().halt_id
    post_mortem, paper = documents(tmp_path, halt_id, ("drawdown_ladder",))
    post_mortem.write_text(f"{halt_id} drawdown_ladder\nSigned: Aryan\n", encoding="utf-8")
    done = (LATER + timedelta(hours=1)).isoformat()
    paper.write_text(
        pass_result(halt_id, ("drawdown_ladder",), completed_at=done), encoding="utf-8"
    )
    with pytest.raises(RestartRefused, match="same file"):
        switch.restart(
            "Aryan", post_mortem, paper, now=LATER + timedelta(days=1), review=post_mortem
        )


def test_a_deleted_state_file_is_lost_history(tmp_path: Path) -> None:
    switch = started(tmp_path)
    switch.path.unlink()
    _, post_mortem, paper = manual_halt(tmp_path, switch, LATER)
    with pytest.raises(RestartRefused):
        switch.restart("Aryan", post_mortem, paper, now=LATER + timedelta(days=1))
    with pytest.raises(RestartRefused, match="review"):
        switch.restart("Aryan", post_mortem, paper, now=LATER + timedelta(days=1))


def test_a_gate_switch_reads_a_practice_folder_as_halted_and_leaves_it_practice(
    tmp_path: Path,
) -> None:
    practice = KillSwitch(tmp_path, practice=True)
    practice.trip("manual", "drill", now=NOW)
    practice.restart_practice("Aryan", "drill", now=NOW)
    assert KillSwitch(tmp_path).status().halted
    KillSwitch(tmp_path).trip("manual", "qp kill", now=LATER)
    practice.restart_practice("Aryan", "drill over", now=LATER)
    assert not practice.status().halted


# -- first start (rules rewrite, fix 14) --------------------------------------------------------


def _journal(folder: Path, table: str | None = None) -> Path:
    """A journal as an order system leaves it, with one row in `table` if given."""
    path = folder / "state.duckdb"
    journal = Journal(path)
    journal.put("initial_cash", "1000000")
    if table == "stops":
        journal.replace_stops({"S": (1, 1.0, Decimal(1))})
    elif table == "restarts":
        journal.put("restarts_seen", "[]")
    elif table == "events":
        journal.add_event("fill", {})
    elif table == "sessions":
        journal.save_session(date(2026, 12, 1), {})
    elif table == "orders":
        journal.save_order(
            OrderRecord(
                "c", date(2026, 12, 1), "S", "buy", "strategy", 1, Decimal(1), None, "t", "open"
            )
        )
    journal.close()
    return path


@pytest.mark.parametrize("journal", ["absent", "empty"])
def test_a_first_start_runs_a_new_switch_and_is_recorded(tmp_path: Path, journal: str) -> None:
    switch = KillSwitch(tmp_path / "kill")
    assert switch.status().halted
    path = _journal(tmp_path) if journal == "empty" else tmp_path / "none.duckdb"
    switch.first_start("Aryan", path, now=NOW)
    status = switch.status()
    assert not status.halted and status.halt_id
    assert not switch.restarts()  # it resets no peak
    state = json.loads(switch.path.read_text(encoding="utf-8"))
    assert [(e["kind"], e["human"]) for e in state["events"]] == [("first_start", "Aryan")]


@pytest.mark.parametrize(
    "table", ["events", "orders", "sessions", "stops", "restarts", "unreadable"]
)
def test_a_first_start_is_refused_over_a_history(tmp_path: Path, table: str) -> None:
    switch = KillSwitch(tmp_path / "kill")
    if table == "unreadable":
        path = tmp_path / "state.duckdb"
        path.write_bytes(b"not a database")
    else:
        path = _journal(tmp_path, table)
    with pytest.raises(RestartRefused, match="journal"):
        switch.first_start("Aryan", path, now=NOW)
    assert switch.status().halted and not switch.path.exists()


@pytest.mark.parametrize("left", ["kill_switch.json", "kill_switch.seen", "kill_switch.corrupt"])
def test_a_first_start_is_refused_over_a_state_file(tmp_path: Path, left: str) -> None:
    (tmp_path / left).write_text("{}", encoding="utf-8")
    with pytest.raises(RestartRefused, match="already"):
        KillSwitch(tmp_path).first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    assert KillSwitch(tmp_path).status().halted


def test_a_first_start_clears_no_halt(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    (tmp_path / "halt--manual--1--x.marker").touch()
    with pytest.raises(RestartRefused, match="marker"):
        switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    assert switch.status().halted


def test_a_first_start_needs_a_person_and_happens_once(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    with pytest.raises(RestartRefused, match="named"):
        switch.first_start("  ", tmp_path / "none.duckdb", now=NOW)
    switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    with pytest.raises(RestartRefused, match="already"):
        switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW)


def test_a_halt_after_a_first_start_is_a_first_kill(tmp_path: Path) -> None:
    """The first start is not part of the halt: it does not date it."""
    switch = KillSwitch(tmp_path)
    switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW - timedelta(days=400))
    switch.trip("manual", "x", now=NOW)
    status = switch.status()
    assert status.halted and status.triggers == {"manual"}
    report, result = tmp_path / "post.md", tmp_path / "pass.json"
    report.write_text(f"{status.halt_id} manual", encoding="utf-8")
    result.write_text(
        json.dumps(
            {
                "result": "pass",
                "halt_id": status.halt_id,
                "completed_at": (NOW + timedelta(hours=1)).isoformat(),
                "triggers": ["manual"],
                "reconciled": True,
            }
        ),
        encoding="utf-8",
    )
    switch.restart("Aryan", report, result, now=NOW + timedelta(hours=2))
    (past,) = switch.restarts()
    assert past.halted_at == NOW and not past.reviewed


def test_a_first_start_in_the_middle_of_a_history_is_not_trusted(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    state = json.loads(switch.path.read_text(encoding="utf-8"))
    state["events"] *= 2
    switch.path.write_text(json.dumps(state), encoding="utf-8")
    assert switch.status().halted


def test_a_practice_first_start_stays_practice(tmp_path: Path) -> None:
    KillSwitch(tmp_path, practice=True).first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    assert not KillSwitch(tmp_path, practice=True).status().halted
    assert KillSwitch(tmp_path).status().halted


def test_a_first_start_is_refused_over_a_lost_journal_s_log(tmp_path: Path) -> None:
    (tmp_path / "state.duckdb.wal").write_bytes(b"x")
    switch = KillSwitch(tmp_path / "kill")
    with pytest.raises(RestartRefused, match="journal"):
        switch.first_start("Aryan", tmp_path / "state.duckdb", now=NOW)
    assert switch.status().halted


def test_the_first_start_records_which_journal_it_looked_at(tmp_path: Path) -> None:
    switch = KillSwitch(tmp_path)
    switch.first_start("Aryan", tmp_path / "none.duckdb", now=NOW)
    (event,) = json.loads(switch.path.read_text(encoding="utf-8"))["events"]
    assert event["journal"] == str((tmp_path / "none.duckdb").resolve())
    assert event["journal_existed"] is False
