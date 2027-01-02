"""What the OMS, the adapters and the pipeline pass to each other. Money is `Decimal`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from qp.risk.gate import Covariance, FlagCheck, Instrument, Quote
from qp.validation.costs import Charges
from qp.validation.costs import Instrument as InstrumentKind

_ZERO = Decimal(0)


class AdapterError(Exception):
    """Something the broker side would not or could not do."""


class AdapterRejected(AdapterError):  # noqa: N818
    """The order was refused: it is not at the broker."""


class AdapterUnknown(AdapterError):  # noqa: N818
    """Whether the broker has the order is not known."""


class AdapterDisabled(AdapterError):  # noqa: N818
    """This adapter may not be used."""


@dataclass(frozen=True)
class Intent:
    """An order someone wants. It becomes a `SentOrder` only through `Oms.submit`."""

    symbol: str
    side: str  # "buy" or "sell"
    quantity: int
    origin: str = "strategy"  # or "kill_switch"
    limit_price: Decimal | None = None  # default: the edge of the price band


@dataclass(frozen=True)
class SentOrder:
    """One ordinary (next-open, limit, delivery) order as it goes to an adapter."""

    client_id: str
    trade_date: date
    symbol: str
    side: str
    quantity: int
    limit_price: Decimal
    tag: str  # the algo tag


@dataclass(frozen=True)
class GttStop:
    """A resting disaster stop (ADR 0007). Never one of the ordinary open orders."""

    quantity: int
    trigger: float
    reference_close: Decimal  # the close it was set or last synced at, for shortfall


@dataclass(frozen=True)
class DayBar:
    """One symbol's session, in traded (unadjusted) prices."""

    isin: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    # new shares per old share since this symbol's previous bar (a split on a day it did not
    # trade belongs to its next bar)
    ratio: Decimal = Decimal(1)


@dataclass(frozen=True)
class CloseCheck:
    """The answer of `qp.data.nse_mcp.close_verification`, with what was asked (ADR 0024)."""

    session: date
    asked: frozenset[str]
    unverified: Mapping[str, str]

    def reason(self, symbol: str) -> str | None:
        """Why the stored close of `symbol` may not be used, or None."""
        if symbol in self.unverified:
            return self.unverified[symbol]
        return None if symbol in self.asked else "not asked"


@dataclass(frozen=True)
class SessionData:
    session: date
    bars: Mapping[str, DayBar]
    check: CloseCheck
    merged: frozenset[str]  # holdings known to be merging or demerged


@dataclass(frozen=True, kw_only=True)
class MarketContext:
    """What the pipeline knows on the evening of `last_session`, for orders on `trade_date`."""

    trade_date: date
    last_session: date
    pending_sessions: int | None
    # sessions up to `last_session` in a row with a held close still unchecked, as known now
    # (`pipelines.paper.unchecked_sessions`); None is unknown, and nothing is traded
    unchecked_sessions: int | None
    quotes: Mapping[str, Quote]
    instruments: Mapping[str, Instrument]
    flags: FlagCheck | None
    atr: Mapping[str, float]
    covariance: Covariance | None
    check: CloseCheck  # of `last_session`, for every symbol held or wanted
    running_share: Decimal  # the running sleeves' total `capital_share`
    bands: Mapping[str, Decimal]  # each stock's exchange price band, where known
    ex_dates: frozenset[str]  # the stocks whose ex-date is `trade_date`


@dataclass(frozen=True)
class Fill:
    fill_id: str
    client_id: str
    session: date
    symbol: str
    isin: str
    side: str
    quantity: int
    price: Decimal  # slippage included
    slippage: Decimal
    top_up: Decimal  # up to `costs.conservative_total_per_side`
    charges: Charges
    instrument: InstrumentKind
    reason: str  # "order" or "stop"

    @property
    def cash_flow(self) -> Decimal:
        """What the fill does to cash. The DP charge is per day, not here."""
        gross = self.price * self.quantity
        costs = self.charges.total + self.top_up
        return -(gross + costs) if self.side == "buy" else gross - costs


@dataclass(frozen=True)
class Execution:
    """One session at the broker."""

    fills: tuple[Fill, ...]
    expired: Mapping[str, str]  # client id -> why it did not fill (in full)
    notes: tuple[str, ...] = ()
