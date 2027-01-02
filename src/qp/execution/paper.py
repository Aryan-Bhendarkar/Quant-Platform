"""The paper broker: next-open fills, resting disaster stops, its own cash and holdings.

It is the other side of the reconciliation: the OMS keeps its own ledger from the fills, and this
keeps what a broker would. Fills follow `qp.validation.backtest`, per session: splits, sells,
buys (never more than the cash), then stops on shares held before today. Orders are limit orders
filled by `qp.decision.limits`; on a split day the limit is in the new shares and the quantity is
unchanged.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from qp.decision.limits import limit_fill
from qp.decision.stops import stop_fill_price
from qp.execution.fills import cost_rates, price_fill, split_quantity
from qp.execution.serial import execution_from, execution_to, order_from, order_to
from qp.execution.types import (
    AdapterRejected,
    Execution,
    Fill,
    GttStop,
    SentOrder,
    SessionData,
)
from qp.risk import config as risk_config
from qp.validation.costs import CostsConfig, settlement_charges


class PaperAdapter:
    dedupes_client_ids = True

    def __init__(self, path: Path, initial_cash: Decimal | None, costs: CostsConfig) -> None:
        """A new account starts with `initial_cash`, or the protected paper capital if None."""
        self.path, self.costs = path, costs
        if path.exists():
            self._state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        else:
            if initial_cash is None:
                initial_cash = risk_config.load().config.capital.paper()
            self._state = {
                "cash": str(initial_cash),
                "positions": {},
                "orders": {},
                "stops": {},
                "sessions": {},
                "seen": [],
            }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        partial = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        with partial.open("w", encoding="utf-8") as handle:
            json.dump(self._state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, self.path)

    def send(self, order: SentOrder) -> None:
        """Take an order. The same client id again is ignored."""
        if order.client_id in self._state["seen"]:
            return
        last = max(self._state["sessions"], default="")
        if order.trade_date.isoformat() <= last:
            raise AdapterRejected(f"the session of {order.trade_date} has run")
        self._state["orders"][order.client_id] = order_to(order)
        self._state["seen"].append(order.client_id)
        self._save()

    def lookup(self, client_id: str) -> SentOrder | None:
        if client_id not in self._state["seen"]:
            return None
        found = self._state["orders"].get(client_id)
        return order_from(found) if found else None

    def cancel(self, client_id: str) -> None:
        if self._state["orders"].pop(client_id, None) is not None:
            self._save()

    def positions(self) -> dict[str, int]:
        return dict(self._state["positions"])

    def cash(self) -> Decimal:
        return Decimal(self._state["cash"])

    def stops(self) -> dict[str, GttStop]:
        return {
            s: GttStop(v["quantity"], v["trigger"], Decimal(v["reference_close"]))
            for s, v in self._state["stops"].items()
        }

    def sync_stops(self, stops: Mapping[str, GttStop]) -> None:
        self._state["stops"] = {
            s: {**asdict(g), "reference_close": str(g.reference_close)} for s, g in stops.items()
        }
        self._save()

    def execute(self, data: SessionData) -> Execution:
        """Run one session. Running it again returns the same result and changes nothing."""
        key = data.session.isoformat()
        if key in self._state["sessions"]:
            return execution_from(self._state["sessions"][key])
        if key < max(self._state["sessions"], default=""):
            raise AdapterRejected(f"{key} is before a session already run")
        run = _Session(self, data)
        run.splits()
        run.orders("sell")
        run.orders("buy")
        run.stops()
        if sold := {f.isin for f in run.fills if f.side == "sell"}:
            run.cash -= settlement_charges(len(sold), data.session, config=self.costs).total
        result = Execution(tuple(run.fills), run.expired, tuple(run.notes))
        self._state["cash"] = str(run.cash)
        self._state["positions"] = {s: q for s, q in run.positions.items() if q}
        self._state["stops"] = {
            s: {**v, "quantity": min(v["quantity"], run.positions[s])}
            for s, v in run.stored.items()
            if run.positions.get(s)
        }
        self._state["orders"] = {
            i: o for i, o in self._state["orders"].items() if o["trade_date"] > key
        }
        self._state["sessions"][key] = execution_to(result)
        self._save()
        return result


class _Session:
    def __init__(self, broker: PaperAdapter, data: SessionData) -> None:
        self.broker, self.data = broker, data
        self.cash = broker.cash()
        self.positions = broker.positions()
        self.bought: dict[str, int] = {}
        self.fills: list[Fill] = []
        self.expired: dict[str, str] = {}
        self.notes: list[str] = []
        self.stored = dict(broker._state["stops"])  # changed only when the session is saved
        self.triggers = {s: v["trigger"] for s, v in self.stored.items()}
        self.today = [
            order_from(o)
            for o in broker._state["orders"].values()
            if o["trade_date"] == data.session.isoformat()
        ]

    def splits(self) -> None:
        for symbol, quantity in list(self.positions.items()):
            bar = self.data.bars.get(symbol)
            if bar is None or bar.ratio == 1:
                continue
            self.positions[symbol], paid = split_quantity(quantity, bar.ratio, bar.open)
            self.cash += paid
        split = {s for s, b in self.data.bars.items() if b.ratio != 1}
        for symbol in split & set(self.triggers):
            self.triggers[symbol] /= float(self.data.bars[symbol].ratio)
            self.stored[symbol] = {
                **self.stored[symbol],
                "trigger": self.triggers[symbol],
                "quantity": self.positions[symbol],
            }

    def orders(self, side: str) -> None:
        for order in sorted((o for o in self.today if o.side == side), key=lambda o: o.symbol):
            if reason := self._fill_order(order):
                self.expired[order.client_id] = reason

    def _fill_order(self, order: SentOrder) -> str | None:
        """Fill what can be filled. Returns why some of it did not."""
        bar = self.data.bars.get(order.symbol)
        if bar is None or bar.open <= 0:
            return "no_price"
        buying = order.side == "buy"
        limit = order.limit_price / bar.ratio
        level = limit_fill(
            float(bar.open), float(bar.low), float(bar.high), float(limit), buying=buying
        )
        if level is None:
            return "limit_not_reached"
        if not buying:
            quantity = min(order.quantity, self.positions.get(order.symbol, 0))
            if quantity:
                self._book(order.client_id, "sell", order.symbol, quantity, level)
            return None if quantity == order.quantity else "not_held"
        _, floor = cost_rates()
        each = price_fill("buy", order.symbol, 1, level, self.data.session, self.broker.costs)
        quantity = min(order.quantity, int(self.cash / (each.price * (1 + floor))))
        while quantity > 0:
            priced = price_fill(
                "buy", order.symbol, quantity, level, self.data.session, self.broker.costs
            )
            if priced.price * quantity + priced.charges.total + priced.top_up <= self.cash:
                break
            quantity -= 1
        if quantity > 0:
            self._book(order.client_id, "buy", order.symbol, quantity, level)
            self.bought[order.symbol] = self.bought.get(order.symbol, 0) + quantity
        return None if quantity == order.quantity else "no_cash"

    def stops(self) -> None:
        for symbol in sorted(self.triggers):
            bar = self.data.bars.get(symbol)
            quantity = self.positions.get(symbol, 0) - self.bought.get(symbol, 0)
            if bar is None or quantity <= 0:
                continue
            try:
                level = stop_fill_price(float(bar.open), float(bar.low), self.triggers[symbol])
            except ValueError:
                self.notes.append(f"bad bar, stop of {symbol} not checked")
                continue
            if level is not None:
                client_id = f"gtt-{self.data.session:%Y%m%d}-{symbol}"
                self._book(client_id, "sell", symbol, quantity, level, reason="stop")

    def _book(  # noqa: PLR0917 (one fill's facts)
        self,
        client_id: str,
        side: str,
        symbol: str,
        quantity: int,
        level: float,
        reason: str = "order",
    ) -> None:
        day: date = self.data.session
        priced = price_fill(side, symbol, quantity, level, day, self.broker.costs)  # type: ignore[arg-type]
        fill = Fill(
            f"{day:%Y%m%d}-{client_id}",
            client_id,
            day,
            symbol,
            self.data.bars[symbol].isin,
            side,
            quantity,
            priced.price,
            priced.slippage,
            priced.top_up,
            priced.charges,
            priced.instrument,
            reason,
        )
        self.fills.append(fill)
        self.cash += fill.cash_flow
        held = self.positions.get(symbol, 0)
        self.positions[symbol] = held + quantity if side == "buy" else held - quantity
