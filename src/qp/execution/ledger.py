"""The OMS's own book, replayed from the recorded events: first in, first out lots and cash."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from qp.execution.fills import split_quantity
from qp.execution.serial import fill_from
from qp.execution.types import Fill
from qp.validation.costs import CostsConfig, SettlementCharges, settlement_charges


def day_settlement(fills: Iterable[Fill], on_date: date, costs: CostsConfig) -> SettlementCharges:
    """The DP charge of one day: once per ISIN sold, however many sells (ADR 0015 s.5)."""
    isins = {f.isin for f in fills if f.side == "sell"}
    return settlement_charges(len(isins), on_date, config=costs)


@dataclass
class Lot:
    quantity: int
    price: Decimal
    day: date


@dataclass
class Ledger:
    cash: Decimal
    lots: dict[str, list[Lot]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # fills that cannot be true of this book

    def quantity(self, symbol: str) -> int:
        return sum(lot.quantity for lot in self.lots.get(symbol, ()))

    def positions(self) -> dict[str, int]:
        return {s: q for s in self.lots if (q := self.quantity(s))}

    def average_price(self, symbol: str) -> Decimal:
        lots = self.lots[symbol]
        return sum((x.price * x.quantity for x in lots), Decimal(0)) / self.quantity(symbol)

    def split(self, symbol: str, ratio: Decimal, open_price: Decimal) -> None:
        lots = self.lots.get(symbol)
        if not lots:
            return
        whole, paid = split_quantity(self.quantity(symbol), ratio, open_price)
        self.cash += paid
        for lot in lots:
            lot.quantity = int(lot.quantity * ratio)
            lot.price /= ratio
        lots[0].quantity += whole - self.quantity(symbol)

    def apply(self, fill: Fill) -> None:
        self.cash += fill.cash_flow
        lots = self.lots.setdefault(fill.symbol, [])
        if fill.side == "buy":
            lots.append(Lot(fill.quantity, fill.price, fill.session))
            return
        left = fill.quantity
        while left and lots:
            used = min(lots[0].quantity, left)
            lots[0].quantity -= used
            left -= used
            if not lots[0].quantity:
                lots.pop(0)
        if left:
            self.problems.append(f"{fill.symbol}: {left} sold that were not held ({fill.fill_id})")


def replay(initial_cash: Decimal, events: Sequence[tuple[str, dict[str, Any]]]) -> Ledger:
    book = Ledger(initial_cash)
    for kind, data in events:
        if kind == "fill":
            book.apply(fill_from(data))
        elif kind == "split":
            book.split(data["symbol"], Decimal(data["ratio"]), Decimal(data["open"]))
        elif kind == "dp":
            book.cash -= Decimal(data["amount"])
        elif kind == "problem":
            book.problems.append(data["detail"])
        else:
            raise ValueError(f"unknown ledger event {kind!r}")
    return book
