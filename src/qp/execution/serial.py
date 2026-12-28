"""JSON forms of the things the paper broker and the journal keep."""

from __future__ import annotations

from dataclasses import asdict, fields
from datetime import date
from decimal import Decimal
from typing import Any

from qp.execution.types import Execution, Fill, SentOrder
from qp.validation.costs import Charges

_MONEY = tuple(f.name for f in fields(Charges) if f.name != "assumed")


def order_to(order: SentOrder) -> dict[str, Any]:
    return {
        **asdict(order),
        "trade_date": order.trade_date.isoformat(),
        "limit_price": str(order.limit_price),
    }


def order_from(raw: dict[str, Any]) -> SentOrder:
    return SentOrder(
        **{
            **raw,
            "trade_date": date.fromisoformat(raw["trade_date"]),
            "limit_price": Decimal(raw["limit_price"]),
        }
    )


def fill_to(fill: Fill) -> dict[str, Any]:
    charged = {name: str(getattr(fill.charges, name)) for name in _MONEY}
    return {
        **asdict(fill),
        "session": fill.session.isoformat(),
        "price": str(fill.price),
        "slippage": str(fill.slippage),
        "top_up": str(fill.top_up),
        "charges": {**charged, "assumed": list(fill.charges.assumed)},
    }


def fill_from(raw: dict[str, Any]) -> Fill:
    charged = raw["charges"]
    return Fill(
        **{
            **raw,
            "session": date.fromisoformat(raw["session"]),
            "price": Decimal(raw["price"]),
            "slippage": Decimal(raw["slippage"]),
            "top_up": Decimal(raw["top_up"]),
            "charges": Charges(
                **{name: Decimal(charged[name]) for name in _MONEY},
                assumed=tuple(charged["assumed"]),
            ),
        }
    )


def execution_to(result: Execution) -> dict[str, Any]:
    return {
        "fills": [fill_to(f) for f in result.fills],
        "expired": dict(result.expired),
        "notes": list(result.notes),
    }


def execution_from(raw: dict[str, Any]) -> Execution:
    return Execution(tuple(fill_from(f) for f in raw["fills"]), raw["expired"], tuple(raw["notes"]))
