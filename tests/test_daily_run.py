"""The daily run: pending sessions, ordering, idempotence, halting, locking and records."""

from datetime import date, datetime
from pathlib import Path
from typing import Literal

import duckdb
import pytest
from filelock import FileLock

from pipelines.daily import LOCK_NAME, Outcome, RunContext, run_daily
from pipelines.steps import Step, StepDeferred
from qp.data import nse_web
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


@pytest.mark.parametrize(
    ("means", "label", "later_status"),
    [("ok", "source: old file", "ok"), ("degraded", "source degraded: old file", "skipped")],
)
def test_a_note_never_fails_the_run_and_its_step_says_what_it_means(
    tmp_path: Path, means: Literal["ok", "degraded"], label: str, later_status: str
) -> None:
    run(tmp_path, at(2), [Step("source", Recorder())])
    later, messages = Recorder(), list[str]()
    steps = [
        Step("source", lambda _: "old file", note_means=means),
        Step("later", later, needs=("source",)),
        Step("unrelated", Recorder()),
    ]
    outcome = run(tmp_path, at(4), steps, messages=messages)  # two sessions
    assert outcome.status == "success"
    assert outcome.detail.count(label) == 1  # once, however many sessions repeat it
    assert label in messages[-1]
    assert bool(later.seen) == (later_status == "ok")
    assert query(
        tmp_path,
        "select distinct step, status, detail from run_steps where session > '2030-01-02' "
        "order by step",
    ) == [
        ("later", later_status, "" if later_status == "ok" else "needs source"),
        ("source", means, "old file"),
        ("unrelated", "ok", ""),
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


class News:
    """A news hook that records when it ran, and the order against the session work."""

    def __init__(self, log: list[str], note: str = "") -> None:
        self.log, self.note = log, note

    def __call__(self, *, only_if_stale: bool = False) -> str:
        self.log.append("news-stale" if only_if_stale else "news")
        return self.note


def run_with_news(data_dir: Path, now: datetime, steps: list[Step], news: News) -> Outcome:
    return run_daily(
        RunContext(
            data_dir=data_dir,
            now=now,
            calendar=CALENDAR,
            steps=steps,
            max_pending=5,
            notify=lambda _: None,
            news=news,
        )
    )


def test_news_runs_after_the_sessions_so_it_cannot_delay_prices(tmp_path: Path) -> None:
    log: list[str] = []
    outcome = run_with_news(
        tmp_path, at(2), [Step("work", lambda day: log.append(f"work {day}"))], News(log, "slow")
    )
    assert log == ["work 2030-01-02", "news"]
    assert outcome.status == "success" and outcome.detail.endswith("News: slow")


def test_news_still_runs_when_a_session_fails_but_not_when_deferred(tmp_path: Path) -> None:
    log: list[str] = []

    def boom(_: date) -> None:
        raise RuntimeError("boom")

    def wait(_: date) -> None:
        raise StepDeferred("not yet")

    assert run_with_news(tmp_path, at(2), [Step("work", boom)], News(log)).status == "failed"
    assert log == ["news"]
    log.clear()
    assert run_with_news(tmp_path, at(2), [Step("work", wait)], News(log)).status == "deferred"
    assert log == []


def test_news_is_asked_to_run_only_if_stale_when_nothing_is_pending(tmp_path: Path) -> None:
    log: list[str] = []
    run_with_news(tmp_path, at(2), [Step("work", Recorder())], News(log))
    log.clear()
    outcome = run_with_news(tmp_path, at(2, 21), [Step("work", Recorder())], News(log))
    assert outcome.status == "nothing_pending" and log == ["news-stale"]


@pytest.mark.parametrize("note", ["prices not yet checked: 2030-01-02", None])
def test_every_run_retries_unchecked_prices_and_alerts(tmp_path: Path, note: str | None) -> None:
    asked: list[date] = []
    alerts: list[str] = []

    def recheck(latest: date) -> str | None:
        asked.append(latest)
        return note

    def context(now: datetime) -> RunContext:
        return RunContext(
            data_dir=tmp_path,
            now=now,
            calendar=CALENDAR,
            steps=[Step("work", Recorder())],
            max_pending=5,
            notify=alerts.append,
            recheck=recheck,
        )

    assert run_daily(context(at(2))).status == "success"
    alerts.clear()
    outcome = run_daily(context(at(2, 21)))
    assert outcome.status == "nothing_pending"
    assert asked == [date(2030, 1, 2)] * 2
    assert any("not yet checked" in a for a in alerts) == (note is not None)


def test_a_retry_that_fails_is_alerted_and_never_fails_the_run(tmp_path: Path) -> None:
    alerts: list[str] = []

    def recheck(_: date) -> str | None:
        raise OSError("disk")

    context = RunContext(
        data_dir=tmp_path,
        now=at(2),
        calendar=CALENDAR,
        steps=[Step("work", Recorder())],
        max_pending=5,
        notify=alerts.append,
        recheck=recheck,
    )
    assert run_daily(context).status == "success"
    assert any("OSError" in a for a in alerts)


def test_an_unsaved_nse_refusal_in_the_retry_fails_the_run(tmp_path: Path) -> None:
    def recheck(_: date) -> str | None:
        raise nse_web.NseRecordError("refusal not saved")

    context = RunContext(
        data_dir=tmp_path,
        now=at(2),
        calendar=CALENDAR,
        steps=[Step("work", Recorder())],
        max_pending=5,
        notify=lambda _: None,
        recheck=recheck,
    )
    assert run_daily(context).status == "failed"
