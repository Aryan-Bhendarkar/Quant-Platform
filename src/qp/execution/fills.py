"""The price and cost of a simulated fill, the same way the backtest computes them (ADR 0015 s.7).

Slippage moves the price, `charges()` is paid on the moved price, and both together are topped up
to `costs.conservative_total_per_side` of the value (spec s.15). Rounding follows
`qp.validation.backtest` to the paisa.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import NamedTuple

import yaml

from qp.risk.config import RiskConfig
from qp.validation.costs import (
    Charges,
    CostsConfig,
    Instrument,
    Side,
    charges,
    etf_instrument,
)

SEGMENT = "NSE_EQ_DELIVERY"
VALIDATION_FILE = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"
_PAISA = Decimal("0.01")
_ZERO = Decimal(0)


class PricedFill(NamedTuple):
    price: Decimal
    charges: Charges
    slippage: Decimal
    top_up: Decimal
    instrument: Instrument


def cost_rates() -> tuple[Decimal, Decimal]:
    """(slippage, minimum total) per side, from `config/validation.yaml`."""
    raw = yaml.safe_load(VALIDATION_FILE.read_text(encoding="utf-8"))["costs"]
    return Decimal(str(raw["slippage_per_side"])), Decimal(str(raw["conservative_total_per_side"]))


def paisa(value: Decimal) -> Decimal:
    return value.quantize(_PAISA, rounding=ROUND_HALF_UP)


def price4(value: float) -> Decimal:
    return Decimal(str(round(value, 4)))


def instrument_of(symbol: str, config: CostsConfig) -> Instrument:
    """ETFs are mapped in `config/costs.yaml`; an unmapped ETF is refused by the gate."""
    return etf_instrument(symbol, config) if symbol in config.etf_instruments else "share"


def price_fill(  # noqa: PLR0917 (one fill's facts)
    side: Side, symbol: str, quantity: int, level: float, on_date: date, config: CostsConfig
) -> PricedFill:
    """A fill of `quantity` at the market price `level`, before slippage."""
    slip, floor = cost_rates()
    raw = price4(level)
    price = price4(level * (1 + float(slip) if side == "buy" else 1 - float(slip)))
    kind = instrument_of(symbol, config)
    charged = charges(
        side,
        quantity,
        price,
        SEGMENT,
        on_date,
        config,
        instrument=kind,
        symbol=symbol,
    )
    slippage = paisa(abs(price - raw) * quantity)
    top_up = max(_ZERO, paisa(floor * price * quantity - charged.total - slippage))
    return PricedFill(price, charged, slippage, top_up, kind)


def limit_price(close: Decimal, side: Side, config: RiskConfig) -> Decimal:
    """The edge of the price band, rounded inwards to the paisa. The exchange tick is not
    applied: the repo holds no verified tick table."""
    band = close * config.orders.max_price_deviation_from_last_close
    if side == "buy":
        return (close + band).quantize(_PAISA, rounding=ROUND_FLOOR)
    return (close - band).quantize(_PAISA, rounding=ROUND_CEILING)


def split_quantity(quantity: int, ratio: Decimal, open_price: Decimal) -> tuple[int, Decimal]:
    """A split or bonus: the new whole shares, and the fraction paid in cash at the open."""
    shares = quantity * ratio
    whole = int(shares)
    return whole, paisa((shares - whole) * open_price)
