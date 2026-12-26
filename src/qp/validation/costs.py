"""Broker and statutory charges and capital-gains tax on NSE cash equity and ETF delivery.

One function for backtest, paper and live. Rates are dated (see `config/costs.yaml` and ADR 0015);
`charges()` picks the rate block whose `effective_from <= on_date`. Money is `decimal.Decimal`
throughout; each returned line is rounded to paisa with `ROUND_HALF_UP`.

A full round trip costs::

    charges("buy", qty, buy_price, segment, buy_date, instrument=kind).total
    + charges("sell", qty, sell_price, segment, sell_date, instrument=kind).total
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

Not covered here. Each line says who owns it instead, because a reader who assumes this module
is the whole cost of a trade will ship a backtest that is too cheap:

  - **Slippage.** The statutory charges below come to roughly 27 bps on a round trip;
    `config/validation.yaml`'s `costs.slippage_per_side: 0.0015` is 30 bps on top of that, so
    slippage is *larger* than everything modelled here. It is applied by the backtest and paper
    fill engines (P1-03, P1-09), not by this module, because it depends on the fill price rather
    than the rate table. A cost total that omits it is roughly half the real figure.
  - **Demat AMC**, around ₹20-25 a month on Angel One plans after the first year: per account per
    year, not per trade. The daily report charges it.
  - **Surcharge on capital-gains tax**: depends on the owner's whole income. `tax()` adds the 4%
    cess on the tax alone. Where surcharge is due, the law charges more than `tax()` says.
  - **Dividend and bonus stripping** (section 94(7) and (8)), which can disallow a loss.
  - **Charges as a deduction from capital gains.** `Trade.gain` is gross. Brokerage, stamp duty,
    the DP charge and GST are deductible transfer expenses (STT correctly is not), and `tax()`
    does not net them off. It also carries no loss into a later year. Both *overstate* tax. With
    surcharge or stripping left out, the figure is still not an upper bound for every taxpayer.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal, Self, cast

import yaml

CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "costs.yaml"
PAISA = Decimal("0.01")
BPS = Decimal("10000")  # 1% = 100 bps; 1 bp = 1e-4 of turnover
HUNDRED = Decimal("100")

Side = Literal["buy", "sell"]
# What is being traded. STT differs between them; nothing else in this module does.
Instrument = Literal["share", "equity_fund_unit", "other_fund_unit"]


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
    # Lines priced from an assumed rate (ADR 0019). Any report built on them must say so.
    assumed: tuple[str, ...] = ()


@dataclass(frozen=True)
class SettlementCharges:
    """Depository charges for one settlement day, rounded to paisa.

    Per selling ISIN per day, so it cannot live in `charges()`: two sells of the same scrip on one
    day are charged once (ADR 0015 §5).
    """

    dp_charge: Decimal
    gst: Decimal
    total: Decimal
    assumed: tuple[str, ...] = ()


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
    # No default, as in charges(): a trade must say whether it is a share or a fund unit, so an ETF
    # cannot be taxed as a share by omission.
    instrument: Instrument
    # The close on 2018-01-31, the value section 55(2)(ac) grandfathers a long-term share bought
    # before 2018-02-01 and sold from 2018-04-01. Read only for such a trade; it raises if missing.
    # If the share did not trade on 2018-01-31, pass the last earlier trading day's close (the Act's
    # own fallback). Give it in the same price basis as buy_price and sell_price: a split or bonus
    # after 2018-01-31 means all three adjusted, or none.
    close_2018_01_31: Decimal | None = None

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
    total_tax: Decimal  # before cess
    cess: Decimal
    total_tax_with_cess: Decimal  # what an after-tax return must use
    # Lines priced from an assumed rate (ADR 0019). Any report built on them must say so.
    assumed: tuple[str, ...] = ()


# -------------------------- config loader ----------------------------------


@dataclass(frozen=True)
class CostsConfig:
    segments: Mapping[str, Mapping[str, list[Mapping[str, Any]]]]
    dp_charge: list[Mapping[str, Any]]
    stcg: list[Mapping[str, Any]]
    ltcg: list[Mapping[str, Any]]
    cess: list[Mapping[str, Any]]
    holding_months_long_term: int
    fy_start_month: int
    fy_start_day: int
    calculator_checked_on: date | None = None
    fund_unit_stt: Mapping[str, list[Mapping[str, Any]]] = field(default_factory=dict)
    etf_instruments: Mapping[str, str] = field(default_factory=dict)
    grandfathering: Mapping[str, Any] = field(default_factory=dict)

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
        checked = raw.get("calculator_checked_on")
        return cls(
            segments=segments,
            dp_charge=list(depository_cfg.get("dp_charge") or []),
            stcg=list(tax_cfg.get("stcg_percent") or []),
            ltcg=list(tax_cfg.get("ltcg_percent") or []),
            cess=list(tax_cfg.get("cess_percent") or []),
            holding_months_long_term=int(tax_cfg.get("holding_months_long_term", 12)),
            fy_start_month=int(fy_cfg.get("start_month", 4)),
            fy_start_day=int(fy_cfg.get("start_day", 1)),
            calculator_checked_on=None if checked is None else _as_date(checked),
            fund_unit_stt=raw.get("fund_unit_stt") or {},
            etf_instruments=raw.get("etf_instruments") or {},
            grandfathering=tax_cfg.get("grandfathering") or {},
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


# -------------------------- instruments ------------------------------------


def etf_instrument(symbol: str, config: CostsConfig | None = None) -> Instrument:
    """The instrument type of an approved ETF. An unmapped symbol raises: never guess "share"."""
    cfg = config or CostsConfig.load()
    kind = cfg.etf_instruments.get(symbol)
    if kind not in ("equity_fund_unit", "other_fund_unit"):
        raise CostsError(f"no instrument type for ETF {symbol!r} in costs config etf_instruments")
    return cast("Instrument", kind)


def _check_symbol_instrument(symbol: str, instrument: Instrument, cfg: CostsConfig) -> None:
    """Raise unless `instrument` agrees with how `etf_instruments` types `symbol`."""
    if instrument == "share":
        if symbol in cfg.etf_instruments:
            raise CostsError(
                f"{symbol} is {cfg.etf_instruments[symbol]} in etf_instruments, not a share"
            )
        return
    mapped = etf_instrument(symbol, cfg)  # raises for an unmapped symbol
    if mapped != instrument:
        raise CostsError(f"{symbol} is {mapped} in etf_instruments, not {instrument}")


def _tables(
    cfg: CostsConfig, segment: str, instrument: str
) -> Mapping[str, list[Mapping[str, Any]]]:
    """The segment's rate tables, with the STT table that applies to `instrument`."""
    if segment not in cfg.segments:
        raise CostsError(f"unknown segment {segment!r}; known: {sorted(cfg.segments)}")
    if instrument == "share":
        return cfg.segments[segment]
    if instrument not in ("equity_fund_unit", "other_fund_unit"):
        raise CostsError(f"unknown instrument {instrument!r}")
    return {**cfg.segments[segment], "stt": list(cfg.fund_unit_stt.get(instrument) or [])}


def _verification(block: Mapping[str, Any], component: str) -> str:
    """The block's stated verification. A block that states none, or an unknown one, raises."""
    value = block.get("verification")
    if value not in VERIFICATION_LEVELS:
        raise CostsError(
            f"{component} block effective {block.get('effective_from')} has verification "
            f"{value!r}; expected one of {VERIFICATION_LEVELS}"
        )
    return str(value)


def _assumed(
    tables: Mapping[str, list[Mapping[str, Any]]], on_date: date, names: Iterable[str]
) -> tuple[str, ...]:
    return tuple(
        name
        for name in names
        if _verification(_pick(list(tables.get(name) or []), on_date, name), name) == "assumed"
    )


# -------------------------- charges() --------------------------------------


def charges(  # noqa: PLR0917  (API matches ticket spec; fine as positional)
    side: Side,
    qty: int,
    price: Decimal | int | float | str,
    segment: str,
    on_date: date,
    config: CostsConfig | None = None,
    *,
    instrument: Instrument,
    symbol: str | None = None,
) -> Charges:
    """Return the per-order charges breakdown rounded to paisa.

    `side` is "buy" or "sell". `segment` is a key in `config/costs.yaml`; only
    "NSE_EQ_DELIVERY" is supported today. `instrument` has no default: pricing an ETF as a share
    overstates its STT, so the caller says which it is (see `etf_instrument()`). Pass `symbol` and
    the instrument is checked against `etf_instruments`: a mapped ETF priced as a share, a share
    priced as a fund unit, or an unmapped fund unit all raise.
    """
    if side not in ("buy", "sell"):
        raise CostsError(f"side must be 'buy' or 'sell', got {side!r}")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        # bool is an int in Python: True would silently price as qty=1.
        raise CostsError(f"qty must be a positive int, got {qty!r}")
    price_dec = Decimal(str(price))
    if price_dec <= 0:
        raise CostsError(f"price must be positive, got {price!r}")

    cfg = config or CostsConfig.load()
    if symbol is not None:
        _check_symbol_instrument(symbol, instrument, cfg)
    blocks = _tables(cfg, segment, instrument)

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
    gst_base = _gst_base(gst_block, components)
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
        assumed=_assumed(
            blocks,
            on_date,
            (
                "brokerage",
                "stt",
                "stamp_duty",
                "exchange_fee",
                "sebi_fee",
                "ipft_fee",
                "gst",
            ),
        ),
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
        assumed=rounded.assumed,
    )


def _gst_base(
    gst_block: Mapping[str, Any],
    components: Mapping[str, Decimal],
) -> Decimal:
    """Sum the components a GST block applies to, raising on anything unrecognised.

    A name in `applies_to` that does not match a component used to be filtered out silently, which
    turned a config typo into a quietly cheaper backtest. ADR 0015 §2: never a silent default.
    """
    if "applies_to" not in gst_block:
        raise CostsError(
            f"gst block effective {gst_block.get('effective_from')} is missing applies_to"
        )
    names = list(gst_block["applies_to"])
    unknown = [name for name in names if name not in components]
    if unknown:
        raise CostsError(
            f"gst block effective {gst_block.get('effective_from')} applies_to names "
            f"{unknown} which are not charge components; known: {sorted(components)}"
        )
    return sum((components[name] for name in names), start=Decimal("0"))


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
    part = block.get("per_part_of_inr")
    if part is not None:
        # "for every Rs N or part thereof": a started part is charged in full.
        unit = Decimal(str(part))
        turnover = (turnover / unit).to_integral_value(rounding=ROUND_CEILING) * unit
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


# -------------------------- rate_verification() ----------------------------


# What stands behind a rate. "calculator": Angel One's calculator shows the figure on its own.
# "calculator_combined": the calculator confirmed it only as part of a sum with other lines.
# "unverified": a circular or statute and no observation at all.
# "assumed": no source for that date, a value chosen under ADR 0019.
VERIFICATION_LEVELS = ("calculator", "calculator_combined", "unverified", "assumed")


def rate_verification(
    segment: str,
    on_date: date,
    config: CostsConfig | None = None,
    *,
    instrument: Instrument,
) -> dict[str, str]:
    """Return what stands behind each rate in force on `on_date`, by component.

    For tear sheets and gates: a result priced from a historical rate must be able to say so. The
    calculator takes no date, so any day before `calculator_checked_on` is "unverified" whichever
    block prices it, as is every rate for a fund unit (only shares were observed). An assumed rate
    is "assumed" on every day. A block that does not state
    its `verification` raises rather than passing as checked.
    """
    cfg = config or CostsConfig.load()
    segment_tables = _tables(cfg, segment, instrument)
    if cfg.calculator_checked_on is None:
        raise CostsError("costs config has no calculator_checked_on date")
    seen = instrument == "share" and on_date >= cfg.calculator_checked_on
    tables = {**segment_tables, "dp_charge": cfg.dp_charge}
    status: dict[str, str] = {}
    for component, blocks in tables.items():
        block = _pick(list(blocks), on_date, component)
        value = _verification(block, component)
        status[component] = value if seen or value == "assumed" else "unverified"
    return status


# -------------------------- settlement_charges() ---------------------------


def settlement_charges(
    sell_isins: int,
    on_date: date,
    *,
    segment: str = "NSE_EQ_DELIVERY",
    config: CostsConfig | None = None,
) -> SettlementCharges:
    """Return the depository charges for one settlement day.

    `sell_isins` is the number of *distinct* ISINs sold that day, not the number of sell orders:
    the DP charge is levied once per ISIN per day, so two sells of the same scrip pay it once.
    Pass 0 on a day with no sells.

    `segment` names the GST block to apply to the charge. It must be an explicit key of
    `config/costs.yaml`'s `segments`, never whichever segment happens to come first in the file:
    ADR 0015 §4 anticipates more segments being added.
    """
    if not isinstance(sell_isins, int) or isinstance(sell_isins, bool) or sell_isins < 0:
        raise CostsError(f"sell_isins must be a non-negative int, got {sell_isins!r}")

    cfg = config or CostsConfig.load()
    if segment not in cfg.segments:
        raise CostsError(f"unknown segment {segment!r}; known: {sorted(cfg.segments)}")
    block = _pick(cfg.dp_charge, on_date, "dp_charge")
    per_isin = Decimal(str(block["per_sell_isin_inr"]))
    dp_charge = per_isin * Decimal(sell_isins)

    if "gst_applies" not in block:
        raise CostsError(
            f"dp_charge block effective {block.get('effective_from')} is missing gst_applies; "
            "state it explicitly rather than defaulting to no GST"
        )
    gst = Decimal("0")
    assumed = ["dp_charge"] if _verification(block, "dp_charge") == "assumed" else []
    if block["gst_applies"] and dp_charge > 0:
        gst_block = _pick(list(cfg.segments[segment].get("gst") or []), on_date, "gst")
        gst = dp_charge * Decimal(str(gst_block["rate"]))
        if _verification(gst_block, "gst") == "assumed":
            assumed.append("gst")

    rounded_dp = _paisa(dp_charge)
    rounded_gst = _paisa(gst)
    return SettlementCharges(
        dp_charge=rounded_dp,
        gst=rounded_gst,
        total=rounded_dp + rounded_gst,
        assumed=tuple(assumed),
    )


# -------------------------- tax() ------------------------------------------


def tax(
    trades: Iterable[Trade],
    config: CostsConfig | None = None,
) -> dict[str, TaxResult]:
    """Return STCG/LTCG capital-gains tax per financial year.

    A trade is long-term when it was held for *more than* 12 months (Section 2(42A) for listed
    equity on which STT is paid), measured in calendar months, not 365 days: buy 2024-01-01 and
    sell 2025-01-01 is exactly 12 months over a leap year, so it is 366 days but still short-term.
    Counting days classified it long-term and taxed it at 12.5% with the ₹1.25 lakh exemption
    instead of 20% — an understatement that flattered any hold straddling 29 February. Trades are
    bucketed by the FY of `sell_date` (the Indian CGT convention: tax triggers on transfer).

    Rate per trade is picked by `sell_date`, so a mid-FY rate change (Finance Act 2024 on
    2024-07-23) taxes each gain at the rate in force on its sell date.

    Inside a financial year a long-term loss is set off against long-term gains only. A short-term
    loss is set off against short-term gains, and what is left of it against long-term gains
    (section 70(2) and (3) of the 1961 Act, section 108(2) of the 2025 Act). Short-term gains go
    first because they are taxed higher; the taxpayer may choose. Within each kind, losses and then
    the exemption come off the gains **lowest rate first**, so each rupee left is taxed at its own
    sell date's rate (owner decision 2026-12-21 for the exemption; the Act does not fix the order).
    Exempt (pre-2018-04-01) long-term gains and losses are outside the computation. The one
    long-term exemption is the block in force at FY end.

    `cess` is the Health and Education Cess on `total_tax`, by sell date; surcharge is not
    included. `total_tax` is before cess; an after-tax return uses `total_tax_with_cess`.

    From 2005-01-03: short-term 10% to 2008-03-31, then 15%; long-term exempt to 2018-03-31, then
    10% above Rs 1 lakh a year (ADR 0015 item 9, sources in docs/research/p0-21-*). A long-term
    sale on or after 2018-04-01 of a share bought before 2018-02-01 is grandfathered: its cost is
    the higher of the actual cost and the lower of `Trade.close_2018_01_31` and the sale price,
    and a trade the rule applies to without that close raises.

    A non-equity fund (LIQUIDBEES) is taxed on different rules that are not modelled, so a trade
    in one raises rather than being taxed at equity rates. So does a fund unit whose symbol is not
    mapped in `etf_instruments`, and a mapped ETF declared a share.
    """
    cfg = config or CostsConfig.load()
    trades = list(trades)
    for trade in trades:
        _check_taxable(trade, cfg)
    by_fy: dict[str, list[Trade]] = {}
    for trade in trades:
        fy = _fy_of(trade.sell_date, cfg)
        by_fy.setdefault(fy, []).append(trade)

    results: dict[str, TaxResult] = {}
    for fy, group in by_fy.items():
        results[fy] = _tax_one_fy(fy, group, cfg)
    return results


def _check_taxable(trade: Trade, cfg: CostsConfig) -> None:
    """Refuse a trade that is not a delivery round trip taxed at the equity rates."""
    if not isinstance(trade.qty, int) or isinstance(trade.qty, bool) or trade.qty <= 0:
        raise CostsError(f"{trade.symbol}: qty must be a positive int, got {trade.qty!r}")
    # A nil cost is real (bonus shares); a negative one, or a sale for nothing, is not.
    if trade.buy_price < 0 or trade.sell_price <= 0:
        raise CostsError(
            f"{trade.symbol}: bad prices, buy {trade.buy_price}, sell {trade.sell_price}"
        )
    if trade.sell_date <= trade.buy_date:
        raise CostsError(
            f"{trade.symbol}: sold {trade.sell_date}, bought {trade.buy_date}; "
            "intraday and short sales are not allowed"
        )
    _check_symbol_instrument(trade.symbol, trade.instrument, cfg)
    if trade.instrument == "other_fund_unit":
        raise CostsError(f"tax on {trade.symbol}, a non-equity fund, is not modelled")


def _tax_one_fy(fy: str, group: list[Trade], cfg: CostsConfig) -> TaxResult:
    fy_end = _fy_end(fy, cfg)

    # Gains are kept per rate block; losses are totalled for the year.
    stcg_gains: dict[date, _RateGain] = {}
    ltcg_gains: dict[date, _RateGain] = {}
    stcg_loss = ltcg_loss = Decimal("0")
    stcg_gain_total = ltcg_gain_total = Decimal("0")

    for trade in group:
        if _is_long_term(trade, cfg):
            block = _pick(cfg.ltcg, trade.sell_date, "ltcg")
            gain = _long_term_gain(trade, cfg)
            ltcg_gain_total += gain
            if block.get("exempt"):
                continue  # section 10(38): neither taxed nor set off
            if gain < 0:
                ltcg_loss -= gain
            else:
                _add_gain(ltcg_gains, block, gain)
        else:
            gain = trade.gain
            stcg_gain_total += gain
            if gain < 0:
                stcg_loss -= gain
            else:
                _add_gain(stcg_gains, _pick(cfg.stcg, trade.sell_date, "stcg"), gain)

    fy_end_ltcg = _pick(cfg.ltcg, fy_end, "ltcg")
    exemption = Decimal(str(fy_end_ltcg.get("exemption_per_fy_inr", 0)))
    stcg_left = _set_off(stcg_gains.values(), stcg_loss)
    # What short-term gains could not absorb goes against long-term gains, never the reverse.
    spare_loss = max(Decimal("0"), stcg_loss - sum(g.gain for g in stcg_gains.values()))
    ltcg_left = _set_off(ltcg_gains.values(), ltcg_loss + spare_loss + exemption)

    stcg_tax = sum((g.gain * g.rate for g in stcg_left), Decimal("0"))
    ltcg_tax = sum((g.gain * g.rate for g in ltcg_left), Decimal("0"))
    ltcg_taxable_total = sum((g.gain for g in ltcg_left), Decimal("0"))

    total_tax = _paisa(stcg_tax + ltcg_tax)
    assumed = _assumed_rates(group, cfg)
    cess_rate, cess_assumed = _cess_rate(group, cfg)
    cess = _paisa((stcg_tax + ltcg_tax) * cess_rate)

    return TaxResult(
        fy=fy,
        stcg_gain=_paisa(stcg_gain_total),
        stcg_tax=_paisa(stcg_tax),
        ltcg_gain=_paisa(ltcg_gain_total),
        ltcg_taxable_after_exemption=_paisa(ltcg_taxable_total),
        ltcg_tax=_paisa(ltcg_tax),
        total_tax=total_tax,
        cess=cess,
        total_tax_with_cess=total_tax + cess,
        assumed=assumed + cess_assumed,
    )


def _assumed_rates(group: list[Trade], cfg: CostsConfig) -> tuple[str, ...]:
    """Which of "stcg" and "ltcg" priced a sale from an assumed block."""
    used: dict[str, list[Mapping[str, Any]]] = {"stcg": [], "ltcg": []}
    for trade in group:
        name = "ltcg" if _is_long_term(trade, cfg) else "stcg"
        table = cfg.ltcg if name == "ltcg" else cfg.stcg
        used[name].append(_pick(table, trade.sell_date, name))
    return tuple(
        name
        for name, blocks in used.items()
        if "assumed" in [_verification(block, name) for block in blocks]
    )


def _add_gain(gains: dict[date, _RateGain], block: Mapping[str, Any], gain: Decimal) -> None:
    key = _as_date(block["effective_from"])
    held = gains[key].gain if key in gains else Decimal("0")
    gains[key] = _RateGain(rate=Decimal(str(block["rate"])), gain=held + gain)


def _set_off(gains: Iterable[_RateGain], amount: Decimal) -> list[_RateGain]:
    """What is left of each gain after `amount` comes off them, lowest rate first."""
    left: list[_RateGain] = []
    for item in sorted(gains, key=lambda g: g.rate):
        used = min(item.gain, amount)
        amount -= used
        left.append(_RateGain(rate=item.rate, gain=item.gain - used))
    return left


def _cess_rate(group: list[Trade], cfg: CostsConfig) -> tuple[Decimal, tuple[str, ...]]:
    """The year's cess as a fraction of tax, and `("cess",)` if any sale's block is assumed."""
    blocks = [_pick(cfg.cess, trade.sell_date, "cess") for trade in group]
    percents = {Decimal(str(block.get("percent", 0))) for block in blocks}
    if not all(1 <= percent <= HUNDRED / 10 for percent in percents):
        # 0.04 typed for 4.0 would quietly charge a hundredth of the cess.
        raise CostsError(f"cess percent must be from 1 to 10, got {sorted(percents)}")
    rates = {percent / HUNDRED for percent in percents}
    if len(rates) != 1:
        raise CostsError(f"the cess changes inside a financial year, not modelled: {sorted(rates)}")
    assumed = any(_verification(block, "cess") == "assumed" for block in blocks)
    return rates.pop(), ("cess",) if assumed else ()


def _long_term_gain(trade: Trade, cfg: CostsConfig) -> Decimal:
    """The gain on a long-term trade, after the 2018 grandfathering where it applies.

    Section 55(2)(ac): a share bought before `acquired_before` and sold on or after
    `sold_on_or_after` costs the higher of what was paid and the lower of the value on
    `value_date` and the sale price. That can lower a gain to nil but never makes a loss or
    turns a loss into a gain.
    """
    rule = cfg.grandfathering
    if not rule:
        return trade.gain
    if not (
        trade.buy_date < _as_date(rule["acquired_before"])
        and trade.sell_date >= _as_date(rule["sold_on_or_after"])
    ):
        return trade.gain
    value_date = _as_date(rule["value_date"])
    close = trade.close_2018_01_31
    if close is None:
        raise CostsError(
            f"{trade.symbol}: bought {trade.buy_date}, sold {trade.sell_date} needs the "
            f"{value_date} close for the 2018 grandfathering rule (section 55(2)(ac))"
        )
    if close <= 0:
        raise CostsError(f"{trade.symbol}: the {value_date} close must be positive, got {close}")
    cost = max(trade.buy_price, min(close, trade.sell_price))
    return (trade.sell_price - cost) * Decimal(trade.qty)


@dataclass(frozen=True)
class _RateGain:
    rate: Decimal
    gain: Decimal


def _months_after(start: date, months: int) -> date:
    """`start` plus `months` calendar months, clamped to the end of the target month.

    Buying on 29 February means the 12-month mark falls on 28 February the next year.
    """
    total = start.year * 12 + (start.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    last_day = monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def _is_long_term(trade: Trade, cfg: CostsConfig) -> bool:
    """True when the holding period exceeds the long-term threshold in calendar months.

    Strict inequality: selling exactly on the 12-month mark is short-term, which is both the law
    and the conservative direction (the higher rate, so no backtest is flattered by a tie).
    """
    return trade.sell_date > _months_after(trade.buy_date, cfg.holding_months_long_term)


def _fy_of(day: date, cfg: CostsConfig) -> str:
    """Indian FY: April 1 to March 31. 2025-04-01 → '2025-26'; 2026-03-31 → '2025-26'."""
    start = date(day.year, cfg.fy_start_month, cfg.fy_start_day)
    first_year = day.year if day >= start else day.year - 1
    return f"{first_year}-{str(first_year + 1)[-2:]}"


def _fy_end(fy: str, cfg: CostsConfig) -> date:
    first_year = int(fy.split("-", maxsplit=1)[0])
    next_start = date(first_year + 1, cfg.fy_start_month, cfg.fy_start_day)
    return date.fromordinal(next_start.toordinal() - 1)
