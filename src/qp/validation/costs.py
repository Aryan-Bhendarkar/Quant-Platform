"""Broker and statutory charges and capital-gains tax on NSE cash equity delivery.

One function for backtest, paper and live. Rates are dated (see `config/costs.yaml` and ADR 0015);
`charges()` picks the rate block whose `effective_from <= on_date`. Money is `decimal.Decimal`
throughout; each returned line is rounded to paisa with `ROUND_HALF_UP`.

A full round trip costs::

    charges("buy", qty, buy_price, segment, buy_date).total
    + charges("sell", qty, sell_price, segment, sell_date).total
    + settlement_charges(sell_isins=1, on_date=sell_date).total

That sum is what reconciles against Angel One's brokerage calculator (five golden round trips in
`tests/fixtures/angel_one_charges.json`, read off the calculator on 2026-12-12 and derived in
`docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`). The DP charge is kept out
of `charges()` because it is levied per selling ISIN per settlement day, not per order: two sells
of one scrip on one day pay it once (ADR 0015 §5).

Angel One's calculator applies the ₹5 brokerage floor to the buy leg only. This module follows
Angel One's published pricing instead and floors both legs, so it charges slightly more than the
calculator on sell orders below ₹5,000 turnover. The calculator also computes in floats and so
rounds half-paisa ties by bit pattern; this module is deliberately not bug-compatible with either.

Not covered here:
  - Surcharge and cess on capital-gains tax: depend on the owner's slab income; the daily report
    adds them from outside this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal, Self

import yaml

CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "costs.yaml"
PAISA = Decimal("0.01")
BPS = Decimal("10000")  # 1% = 100 bps; 1 bp = 1e-4 of turnover
HUNDRED = Decimal("100")

Side = Literal["buy", "sell"]


class CostsError(Exception):
    """Costs or tax cannot be computed: unknown rate, bad input, missing config."""


# -------------------------- data classes -----------------------------------


@dataclass(frozen=True)
class Charges:
    """Line-by-line and total charges for one order, rounded to paisa."""

    brokerage: Decimal
    stt: Decimal
    stamp_duty: Decimal
    exchange_fee: Decimal
    sebi_fee: Decimal
    ipft_fee: Decimal
    gst: Decimal
    total: Decimal


@dataclass(frozen=True)
class SettlementCharges:
    """Depository charges for one settlement day, rounded to paisa.

    Per selling ISIN per day, so it cannot live in `charges()`: two sells of the same scrip on one
    day are charged once (ADR 0015 §5).
    """

    dp_charge: Decimal
    gst: Decimal
    total: Decimal


@dataclass(frozen=True)
class Trade:
    """One round-trip: opened on `buy_date`, closed on `sell_date`.

    Used by `tax()` to classify short-/long-term and compute capital-gains tax.
    """

    symbol: str
    buy_date: date
    sell_date: date
    qty: int
    buy_price: Decimal
    sell_price: Decimal

    @property
    def holding_days(self) -> int:
        return (self.sell_date - self.buy_date).days

    @property
    def gain(self) -> Decimal:
        return (self.sell_price - self.buy_price) * Decimal(self.qty)


@dataclass(frozen=True)
class TaxResult:
    """Capital-gains tax for one financial year."""

    fy: str
    stcg_gain: Decimal
    stcg_tax: Decimal
    ltcg_gain: Decimal
    ltcg_taxable_after_exemption: Decimal
    ltcg_tax: Decimal
    total_tax: Decimal


# -------------------------- config loader ----------------------------------


@dataclass(frozen=True)
class CostsConfig:
    segments: Mapping[str, Mapping[str, list[Mapping[str, Any]]]]
    dp_charge: list[Mapping[str, Any]]
    stcg: list[Mapping[str, Any]]
    ltcg: list[Mapping[str, Any]]
    holding_days_long_term: int
    fy_start_month: int
    fy_start_day: int

    @classmethod
    def load(cls, path: Path | None = None) -> Self:
        path = path or CONFIG_PATH
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise CostsError(f"cannot read costs config {path}: {error}") from error
        if not isinstance(raw, dict):
            raise CostsError(f"costs config {path} is not a mapping")
        segments = raw.get("segments") or {}
        depository_cfg = raw.get("depository") or {}
        tax_cfg = raw.get("tax") or {}
        fy_cfg = raw.get("fiscal_year") or {}
        return cls(
            segments=segments,
            dp_charge=list(depository_cfg.get("dp_charge") or []),
            stcg=list(tax_cfg.get("stcg_percent") or []),
            ltcg=list(tax_cfg.get("ltcg_percent") or []),
            holding_days_long_term=int(tax_cfg.get("holding_days_long_term", 365)),
            fy_start_month=int(fy_cfg.get("start_month", 4)),
            fy_start_day=int(fy_cfg.get("start_day", 1)),
        )


# -------------------------- helpers ----------------------------------------


def _as_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise CostsError(f"cannot read effective_from {value!r} as a date")


def _pick(blocks: list[Mapping[str, Any]], on_date: date, label: str) -> Mapping[str, Any]:
    """Return the last block whose effective_from <= on_date."""
    chosen: Mapping[str, Any] | None = None
    for block in blocks:
        if _as_date(block["effective_from"]) <= on_date:
            chosen = block
    if chosen is None:
        raise CostsError(f"no {label} rate in force on {on_date} (earliest block is later)")
    return chosen


def _paisa(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


def _bps_of(turnover: Decimal, bps: Any) -> Decimal:
    return turnover * Decimal(str(bps)) / BPS


# -------------------------- charges() --------------------------------------


def charges(  # noqa: PLR0917  (API matches ticket spec; fine as positional)
    side: Side,
    qty: int,
    price: Decimal | int | float | str,
    segment: str,
    on_date: date,
    config: CostsConfig | None = None,
) -> Charges:
    """Return the per-order charges breakdown rounded to paisa.

    `side` is "buy" or "sell". `segment` is a key in `config/costs.yaml`; only
    "NSE_EQ_DELIVERY" is supported today.
    """
    if side not in ("buy", "sell"):
        raise CostsError(f"side must be 'buy' or 'sell', got {side!r}")
    if not isinstance(qty, int) or qty <= 0:
        raise CostsError(f"qty must be a positive int, got {qty!r}")
    price_dec = Decimal(str(price))
    if price_dec <= 0:
        raise CostsError(f"price must be positive, got {price!r}")

    cfg = config or CostsConfig.load()
    if segment not in cfg.segments:
        raise CostsError(f"unknown segment {segment!r}; known: {sorted(cfg.segments)}")
    blocks = cfg.segments[segment]

    turnover = price_dec * Decimal(qty)
    brokerage = _brokerage(blocks, side, turnover, on_date)
    stt = _side_bps(blocks, "stt", side, turnover, on_date)
    stamp_duty = _side_bps(blocks, "stamp_duty", side, turnover, on_date)
    exchange_fee = _side_bps(blocks, "exchange_fee", side, turnover, on_date)
    sebi_fee = _side_bps(blocks, "sebi_fee", side, turnover, on_date)
    ipft_fee = _side_bps(blocks, "ipft_fee", side, turnover, on_date)

    gst_block = _pick(list(blocks.get("gst") or []), on_date, "gst")
    components = {
        "brokerage": brokerage,
        "exchange_fee": exchange_fee,
        "sebi_fee": sebi_fee,
        "ipft_fee": ipft_fee,
    }
    gst_base = sum(
        (components[name] for name in gst_block.get("applies_to", []) if name in components),
        start=Decimal("0"),
    )
    gst = gst_base * Decimal(str(gst_block["rate"]))

    rounded = Charges(
        brokerage=_paisa(brokerage),
        stt=_paisa(stt),
        stamp_duty=_paisa(stamp_duty),
        exchange_fee=_paisa(exchange_fee),
        sebi_fee=_paisa(sebi_fee),
        ipft_fee=_paisa(ipft_fee),
        gst=_paisa(gst),
        total=Decimal("0.00"),
    )
    total = (
        rounded.brokerage
        + rounded.stt
        + rounded.stamp_duty
        + rounded.exchange_fee
        + rounded.sebi_fee
        + rounded.ipft_fee
        + rounded.gst
    )
    return Charges(
        brokerage=rounded.brokerage,
        stt=rounded.stt,
        stamp_duty=rounded.stamp_duty,
        exchange_fee=rounded.exchange_fee,
        sebi_fee=rounded.sebi_fee,
        ipft_fee=rounded.ipft_fee,
        gst=rounded.gst,
        total=total,
    )


def _side_bps(
    blocks: Mapping[str, list[Mapping[str, Any]]],
    key: str,
    side: Side,
    turnover: Decimal,
    on_date: date,
) -> Decimal:
    block = _pick(list(blocks.get(key) or []), on_date, key)
    field = "buy_bps" if side == "buy" else "sell_bps"
    if field not in block:
        raise CostsError(f"{key} block effective {block.get('effective_from')} is missing {field}")
    return _bps_of(turnover, block[field])


def _brokerage(
    blocks: Mapping[str, list[Mapping[str, Any]]],
    side: Side,
    turnover: Decimal,
    on_date: date,
) -> Decimal:
    block = _pick(list(blocks.get("brokerage") or []), on_date, "brokerage")
    model = block.get("model")
    if model == "percent_capped":
        # Angel One delivery: lower of the cap or the percent charge, never below the floor.
        # The floor applies to both legs (published pricing); their calculator floors buy only.
        raw = turnover * Decimal(str(block["percent_of_turnover"])) / HUNDRED
        capped = min(Decimal(str(block["cap_per_order_inr"])), raw)
        return max(Decimal(str(block["min_per_order_inr"])), capped)
    _ = side  # not used for delivery-equity models today; reserved for future segments
    raise CostsError(f"unknown brokerage model {model!r}")


# -------------------------- settlement_charges() ---------------------------


def settlement_charges(
    sell_isins: int,
    on_date: date,
    config: CostsConfig | None = None,
) -> SettlementCharges:
    """Return the depository charges for one settlement day.

    `sell_isins` is the number of *distinct* ISINs sold that day, not the number of sell orders:
    the DP charge is levied once per ISIN per day, so two sells of the same scrip pay it once.
    Pass 0 on a day with no sells.
    """
    if not isinstance(sell_isins, int) or isinstance(sell_isins, bool) or sell_isins < 0:
        raise CostsError(f"sell_isins must be a non-negative int, got {sell_isins!r}")

    cfg = config or CostsConfig.load()
    block = _pick(cfg.dp_charge, on_date, "dp_charge")
    per_isin = Decimal(str(block["per_sell_isin_inr"]))
    dp_charge = per_isin * Decimal(sell_isins)

    gst = Decimal("0")
    if block.get("gst_applies", False) and dp_charge > 0:
        segment_blocks = next(iter(cfg.segments.values()), {})
        gst_block = _pick(list(segment_blocks.get("gst") or []), on_date, "gst")
        gst = dp_charge * Decimal(str(gst_block["rate"]))

    rounded_dp = _paisa(dp_charge)
    rounded_gst = _paisa(gst)
    return SettlementCharges(
        dp_charge=rounded_dp,
        gst=rounded_gst,
        total=rounded_dp + rounded_gst,
    )


# -------------------------- tax() ------------------------------------------


def tax(
    trades: Iterable[Trade],
    config: CostsConfig | None = None,
) -> dict[str, TaxResult]:
    """Return STCG/LTCG capital-gains tax per financial year.

    Trades are classified by `holding_days > holding_days_long_term` (365 by default) and bucketed
    by the FY of `sell_date` (the Indian CGT convention: tax triggers on transfer).

    Rate per trade is picked by `sell_date`, so a mid-FY rate change (e.g. Finance Act 2024 on
    2024-07-23) taxes each trade at the rate in force on its sell date. The FY-wide LTCG exemption
    is the one effective at FY end (the taxpayer-favourable reading of Section 112A after the 2024
    amendment) and is applied to the highest-rate regime first (also taxpayer-favourable).

    Not included: surcharge and cess (owner's slab income, computed outside this module).
    """
    cfg = config or CostsConfig.load()
    by_fy: dict[str, list[Trade]] = {}
    for trade in trades:
        fy = _fy_of(trade.sell_date, cfg)
        by_fy.setdefault(fy, []).append(trade)

    results: dict[str, TaxResult] = {}
    for fy, group in by_fy.items():
        results[fy] = _tax_one_fy(fy, group, cfg)
    return results


def _tax_one_fy(fy: str, group: list[Trade], cfg: CostsConfig) -> TaxResult:
    fy_end = _fy_end(fy, cfg)

    # Per-regime (block effective_from) buckets of net gain, keeping each block for its rate.
    stcg_buckets: dict[date, _RegimeBucket] = {}
    ltcg_buckets: dict[date, _RegimeBucket] = {}
    stcg_gain_total = Decimal("0")
    ltcg_gain_total = Decimal("0")

    for trade in group:
        if trade.holding_days > cfg.holding_days_long_term:
            block = _pick(cfg.ltcg, trade.sell_date, "ltcg")
            key = _as_date(block["effective_from"])
            bucket = ltcg_buckets.setdefault(key, _RegimeBucket(block=block, gain=Decimal("0")))
            ltcg_buckets[key] = _RegimeBucket(block=bucket.block, gain=bucket.gain + trade.gain)
            ltcg_gain_total += trade.gain
        else:
            block = _pick(cfg.stcg, trade.sell_date, "stcg")
            key = _as_date(block["effective_from"])
            bucket = stcg_buckets.setdefault(key, _RegimeBucket(block=block, gain=Decimal("0")))
            stcg_buckets[key] = _RegimeBucket(block=bucket.block, gain=bucket.gain + trade.gain)
            stcg_gain_total += trade.gain

    # STCG: each regime's net gain taxed at its own rate (losses offset within the regime).
    stcg_tax = Decimal("0")
    for bucket in stcg_buckets.values():
        rate = Decimal(str(bucket.block["rate"]))
        stcg_tax += max(Decimal("0"), bucket.gain) * rate

    # LTCG: FY-end exemption, applied highest-rate regime first (taxpayer-favourable).
    fy_end_ltcg = _pick(cfg.ltcg, fy_end, "ltcg")
    exemption_left = Decimal(str(fy_end_ltcg.get("exemption_per_fy_inr", 0)))
    ltcg_tax = Decimal("0")
    ltcg_taxable_total = Decimal("0")
    highest_rate_first = sorted(
        ltcg_buckets.values(),
        key=lambda b: Decimal(str(b.block["rate"])),
        reverse=True,
    )
    for bucket in highest_rate_first:
        rate = Decimal(str(bucket.block["rate"]))
        gain = max(Decimal("0"), bucket.gain)
        exempt_here = min(gain, exemption_left)
        taxable = gain - exempt_here
        exemption_left -= exempt_here
        ltcg_taxable_total += taxable
        ltcg_tax += taxable * rate

    return TaxResult(
        fy=fy,
        stcg_gain=_paisa(stcg_gain_total),
        stcg_tax=_paisa(stcg_tax),
        ltcg_gain=_paisa(ltcg_gain_total),
        ltcg_taxable_after_exemption=_paisa(ltcg_taxable_total),
        ltcg_tax=_paisa(ltcg_tax),
        total_tax=_paisa(stcg_tax + ltcg_tax),
    )


@dataclass(frozen=True)
class _RegimeBucket:
    block: Mapping[str, Any]
    gain: Decimal


def _fy_of(day: date, cfg: CostsConfig) -> str:
    """Indian FY: April 1 to March 31. 2025-04-01 → '2025-26'; 2026-03-31 → '2025-26'."""
    start = date(day.year, cfg.fy_start_month, cfg.fy_start_day)
    first_year = day.year if day >= start else day.year - 1
    return f"{first_year}-{str(first_year + 1)[-2:]}"


def _fy_end(fy: str, cfg: CostsConfig) -> date:
    first_year = int(fy.split("-", maxsplit=1)[0])
    next_start = date(first_year + 1, cfg.fy_start_month, cfg.fy_start_day)
    return date.fromordinal(next_start.toordinal() - 1)
