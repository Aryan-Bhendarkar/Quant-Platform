"""Run records in `state.duckdb`. Only the daily run writes this file."""

from datetime import date, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import duckdb

SCHEMA = """
create table if not exists runs (
    run_id varchar primary key, started_at varchar not null, ended_at varchar,
    status varchar not null, detail varchar not null);
create table if not exists run_steps (
    run_id varchar not null, session date not null, step varchar not null,
    status varchar not null, detail varchar not null);
create table if not exists completed_sessions (
    session date primary key, run_id varchar not null);
"""


class State:
    def __init__(self, path: Path) -> None:
        self._con = duckdb.connect(str(path))
        self._con.execute(SCHEMA)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._con.close()

    def last_completed_session(self) -> date | None:
        row = self._con.execute("select max(session) from completed_sessions").fetchone()
        value = row[0] if row else None
        return value if isinstance(value, date) else None

    def start_run(self, run_id: str, started_at: datetime) -> None:
        self._con.execute(
            "insert into runs values (?, ?, null, 'running', '')",
            [run_id, started_at.isoformat()],
        )

    def finish_run(self, run_id: str, ended_at: datetime, status: str, detail: str) -> None:
        self._con.execute(
            "update runs set ended_at = ?, status = ?, detail = ? where run_id = ?",
            [ended_at.isoformat(), status, detail, run_id],
        )

    def record_step(
        self, run_id: str, session: date, step: str, status: str, detail: str = ""
    ) -> None:
        self._con.execute(
            "insert into run_steps values (?, ?, ?, ?, ?)",
            [run_id, session, step, status, detail],
        )

    def complete_session(self, run_id: str, session: date) -> None:
        self._con.execute("insert into completed_sessions values (?, ?)", [session, run_id])
