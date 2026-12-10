"""The daily run: pending sessions, ordering, idempotence, halting, locking and records."""

from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest
from filelock import FileLock

from pipelines.daily import LOCK_NAME, Outcome, RunContext, run_daily
from pipelines.steps import Step, StepDeferred
from qp.data.calendar import IST, NseCalendar

# Made-up calendar. 2030-01-01 is a Tuesday; no holidays.
CALENDAR = NseCalendar(holidays={2030: frozenset()}, special_sessions=frozenset())


def at(day: int, hour: int = 20) -> datetime:
    return datetime(2030, 1, day, hour, 0, tzinfo=IST)


class Recorder:
    def __init__(self, fail_on: date | None = None) -> None:
        self.seen: list[date] = []
        self.fail_on = fail_on

    def __call__(self, session: date) -> None:
        if session == self.fail_on:
            raise RuntimeError("boom")
        self.seen.append(session)


def run(
    data_dir: Path,
    now: datetime,
    steps: list[Step],
    *,
    messages: list[str] | None = None,
    max_pending: int = 5,
    catch_up_all: bool = False,
) -> Outcome:
    sink = messages if messages is not None else []
    return run_daily(
        RunContext(
            data_dir=data_dir,
            now=now,
            calendar=CALENDAR,
            steps=steps,
            max_pending=max_pending,
            notify=sink.append,
            catch_up_all=catch_up_all,
        )
    )


def query(data_dir: Path, sql: str) -> list[tuple[object, ...]]:
    with duckdb.connect(str(data_dir / "state.duckdb"), read_only=True) as con:
        return con.execute(sql).fetchall()


def test_first_run_processes_only_latest_session(tmp_path: Path) -> None:
    work = Recorder()
    outcome = run(tmp_path, at(8), [Step("work", work)])
    assert outcome.status == "success"
    assert work.seen == [date(2030, 1, 8)]


def test_catch_up_runs_missed_sessions_in_order(tmp_path: Path) -> None:
    work = Recorder()
    run(tmp_path, at(2), [Step("work", work)])
    run(tmp_path, at(7), [Step("work", work)])
    assert work.seen == [date(2030, 1, d) for d in (2, 3, 4, 7)]


def test_second_run_does_nothing_and_stays_quiet(tmp_path: Path) -> None:
    work, messages = Recorder(), list[str]()
    run(tmp_path, at(2), [Step("work", work)], messages=messages)
    messages.clear()
    outcome = run(tmp_path, at(2, 21), [Step("work", work)], messages=messages)
    assert outcome.status == "nothing_pending"
    assert outcome.exit_code == 0
    assert work.seen == [date(2030, 1, 2)]
    assert messages == []
    assert len(query(tmp_path, "select * from runs")) == 2


def test_unbuilt_step_and_its_dependants_are_skipped(tmp_path: Path) -> None:
    later = Recorder()
    steps = [Step("data", None), Step("features", later, needs=("data",))]
    outcome = run(tmp_path, at(2), steps)
    assert outcome.status == "success"
    assert later.seen == []
    assert query(tmp_path, "select step, status from run_steps order by step") == [
        ("data", "skipped"),
        ("features", "skipped"),
    ]


def test_failure_stops_the_run_and_is_retried(tmp_path: Path) -> None:
    run(tmp_path, at(2), [Step("work", Recorder())])
    messages: list[str] = []
    failing = Recorder(fail_on=date(2030, 1, 4))
    outcome = run(tmp_path, at(7), [Step("work", failing)], messages=messages)
    assert outcome.status == "failed"
    assert outcome.exit_code == 1
    assert failing.seen == [date(2030, 1, 3)]  # never skips past a failed session
    assert "boom" in messages[-1]

    retry = Recorder()
    run(tmp_path, at(7, 21), [Step("work", retry)])
    assert retry.seen == [date(2030, 1, 4), date(2030, 1, 7)]


def test_a_deferred_step_leaves_the_session_pending_without_an_alert(tmp_path: Path) -> None:
    run(tmp_path, at(2), [Step("work", Recorder())])

    def not_yet(_: date) -> None:
        raise StepDeferred("close not final before 18:00 IST")

    messages: list[str] = []
    outcome = run(tmp_path, at(3, 17), [Step("work", not_yet)], messages=messages)
    assert outcome.status == "deferred"
    assert "18:00" in outcome.detail
    assert messages == []
    later = Recorder()
    run(tmp_path, at(3, 20), [Step("work", later)])
    assert later.seen == [date(2030, 1, 3)]


def test_halts_when_too_many_sessions_are_pending(tmp_path: Path) -> None:
    run(tmp_path, at(2), [Step("work", Recorder())])
    work, messages = Recorder(), list[str]()
    outcome = run(tmp_path, at(14), [Step("work", work)], messages=messages, max_pending=5)
    assert outcome.status == "halted"
    assert outcome.exit_code == 2
    assert work.seen == []
    assert "--catch-up-all" in messages[-1]


def test_owner_can_force_a_long_catch_up(tmp_path: Path) -> None:
    run(tmp_path, at(2), [Step("work", Recorder())])
    work = Recorder()
    outcome = run(tmp_path, at(14), [Step("work", work)], catch_up_all=True)
    assert outcome.status == "success"
    assert len(work.seen) == 8


def test_held_lock_stops_a_second_run(tmp_path: Path) -> None:
    work = Recorder()
    with FileLock(tmp_path / LOCK_NAME):
        outcome = run(tmp_path, at(2), [Step("work", work)])
    assert outcome.status == "locked"
    assert outcome.exit_code == 4
    assert work.seen == []


@pytest.mark.parametrize(
    ("now", "status"),
    [
        (at(2, 20), "deferred"),
        (datetime(2030, 1, 3, 8, 29, tzinfo=IST), "deferred"),
        (datetime(2030, 1, 3, 8, 30, tzinfo=IST), "success"),  # deadline reached
    ],
)
def test_eco_mode_defers_until_the_deadline(tmp_path: Path, now: datetime, status: str) -> None:
    (tmp_path / "eco.flag").touch()
    outcome = run(tmp_path, now, [Step("work", Recorder())])
    assert outcome.status == status
    assert outcome.exit_code == (3 if status == "deferred" else 0)


def test_broken_notifier_does_not_fail_the_run(tmp_path: Path) -> None:
    def broken(_: str) -> None:
        raise OSError("network down")

    context = RunContext(
        data_dir=tmp_path,
        now=at(2),
        calendar=CALENDAR,
        steps=[Step("work", Recorder())],
        max_pending=5,
        notify=broken,
    )
    outcome = run_daily(context)
    assert outcome.status == "success"


def test_uncovered_calendar_year_fails_and_alerts(tmp_path: Path) -> None:
    messages: list[str] = []
    outcome = run(tmp_path, datetime(2031, 3, 3, 20, 0, tzinfo=IST), [], messages=messages)
    assert outcome.status == "failed"
    assert "2031" in messages[-1]
