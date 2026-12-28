"""The OMS's records in the state DuckDB file: orders, ledger events, sessions, resting stops.

An order is written as `pending` and committed before it goes to the adapter, so a crash can never
leave an order at the broker that the OMS does not know it may have sent.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass, fields
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

SCHEMA = """
create table if not exists oms_meta (key varchar primary key, value varchar not null);
create table if not exists oms_orders (
    client_id varchar primary key, trade_date date not null, symbol varchar not null,
    side varchar not null, origin varchar not null, quantity bigint not null,
    limit_price varchar not null, decision_close varchar, tag varchar not null,
    status varchar not null, reasons varchar not null, filled_quantity bigint not null,
    fill_price varchar, shortfall_bps varchar);
create sequence if not exists oms_seq;
create table if not exists oms_events (
    seq bigint default nextval('oms_seq'), kind varchar not null, payload varchar not null);
create table if not exists oms_sessions (session date primary key, report varchar not null);
create table if not exists oms_stops (
    symbol varchar primary key, quantity bigint not null, trigger double not null,
    reference_close varchar not null);
"""


@dataclass(frozen=True)
class OrderRecord:
    client_id: str
    trade_date: date
    symbol: str
    side: str
    origin: str
    quantity: int
    limit_price: Decimal
    decision_close: Decimal | None
    tag: str
    status: str
    reasons: tuple[str, ...] = ()
    filled_quantity: int = 0
    fill_price: Decimal | None = None
    shortfall_bps: Decimal | None = None


_DECIMALS = ("limit_price", "decision_close", "fill_price", "shortfall_bps")


def _order(row: tuple[Any, ...]) -> OrderRecord:
    values = dict(zip((f.name for f in fields(OrderRecord)), row, strict=True))
    for name in _DECIMALS:
        values[name] = None if values[name] is None else Decimal(values[name])
    values["reasons"] = tuple(json.loads(values["reasons"]))
    return OrderRecord(**values)


class Journal:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(path))
        self._con.execute(SCHEMA)

    def close(self) -> None:
        self._con.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All of it or none of it."""
        self._con.execute("begin")
        try:
            yield
        except BaseException:
            self._con.execute("rollback")
            raise
        self._con.execute("commit")

    def get(self, key: str) -> str | None:
        row = self._con.execute("select value from oms_meta where key = ?", [key]).fetchone()
        return str(row[0]) if row else None

    def put(self, key: str, value: str) -> None:
        self._con.execute("insert or replace into oms_meta values (?, ?)", [key, value])

    def save_order(self, order: OrderRecord) -> None:
        row = list(astuple(order))
        for index, field in enumerate(fields(OrderRecord)):
            if field.name in _DECIMALS and row[index] is not None:
                row[index] = str(row[index])
            elif field.name == "reasons":
                row[index] = json.dumps(list(row[index]))
        marks = ", ".join("?" * len(row))
        self._con.execute(f"insert or replace into oms_orders values ({marks})", row)  # noqa: S608

    def order(self, client_id: str) -> OrderRecord | None:
        row = self._con.execute(
            "select * from oms_orders where client_id = ?", [client_id]
        ).fetchone()
        return _order(row) if row else None

    def orders(self) -> list[OrderRecord]:
        rows = self._con.execute("select * from oms_orders order by trade_date, client_id")
        return [_order(row) for row in rows.fetchall()]

    def add_event(self, kind: str, payload: dict[str, Any]) -> None:
        self._con.execute(
            "insert into oms_events (kind, payload) values (?, ?)", [kind, json.dumps(payload)]
        )

    def events(self) -> list[tuple[str, dict[str, Any]]]:
        rows = self._con.execute("select kind, payload from oms_events order by seq").fetchall()
        return [(kind, json.loads(payload)) for kind, payload in rows]

    def save_session(self, session: date, report: dict[str, Any]) -> None:
        self._con.execute("insert into oms_sessions values (?, ?)", [session, json.dumps(report)])

    def sessions(self) -> dict[date, dict[str, Any]]:
        rows = self._con.execute("select session, report from oms_sessions order by session")
        return {session: json.loads(report) for session, report in rows.fetchall()}

    def stops(self) -> dict[str, tuple[int, float, Decimal]]:
        rows = self._con.execute("select * from oms_stops order by symbol").fetchall()
        return {s: (q, t, Decimal(c)) for s, q, t, c in rows}

    def replace_stops(self, stops: dict[str, tuple[int, float, Decimal]]) -> None:
        self._con.execute("delete from oms_stops")
        for symbol, (quantity, trigger, close) in stops.items():
            self._con.execute(
                "insert into oms_stops values (?, ?, ?, ?)", [symbol, quantity, trigger, str(close)]
            )
