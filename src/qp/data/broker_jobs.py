"""SmartAPI daily fallback for the `market_data` step (ADR 0013).

SmartAPI rewrites earlier candles once a split, bonus, rights issue or demerger goes ex, so a
candle is the price traded on its date only if no such event took effect between its session and
the fetch. Each request therefore also covers the symbol's **anchor**: the last session already
stored for it (broker or bhavcopy). If the re-fetched anchor equals the stored one, nothing was
restated and every new candle is as traded. If it differs, older candles in the batch may be
adjusted: only the newest session is kept, and only if it was fetched before the next session
could have opened.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from qp.data.calendar import IST
from qp.data.smartapi import (
    BROKER_SCHEMA,
    candles_frame,
    differs,
    read_broker_prices,
    store_broker_prices,
)
from qp.data.store import read_prices
from qp.data.update import MissingDataError

DAILY_TOP_N = 250  # about 7.5 minutes at the documented 2,000 candle requests per hour
MIN_COVERAGE = 0.9  # share of requested symbols that must have a candle for a session
NEXT_OPEN = time(9, 15)  # IST; an ex-date takes effect from the next session's open
log = logging.getLogger("qp.data.broker")


class CandleSource(Protocol):
    def daily_candles(self, token: str, start: date, end: date) -> list[list[Any]]: ...


@dataclass
class FetchReport:
    added: int = 0
    restated: dict[str, float] = field(default_factory=dict)  # symbol -> stored/fetched anchor
    dropped: dict[str, list[date]] = field(default_factory=dict)  # sessions not trusted


def daily_symbols(
    data_dir: Path, etfs: Iterable[str], *, on_or_before: date, top_n: int = DAILY_TOP_N
) -> list[str]:
    """Allowed ETFs plus the `top_n` EQ stocks by traded value on the latest bhavcopy day on or
    before `on_or_before` (never a later day)."""
    prices = read_prices(data_dir).filter(
        (pl.col("series") == "EQ") & (pl.col("date") <= on_or_before)
    )
    if prices.is_empty():
        raise MissingDataError(
            f"no stored bhavcopy on or before {on_or_before} to choose daily symbols from"
        )
    latest = prices.filter(pl.col("date") == pl.col("date").max())
    top = latest.sort("turnover", descending=True).head(top_n)["symbol"].to_list()
    chosen = sorted({*top, *etfs})
    log.info("daily symbols: %d from the bhavcopy of %s", len(chosen), latest["date"][0])
    return chosen


def _anchors(data_dir: Path, symbols: Collection[str], before: date) -> pl.DataFrame:
    """Last stored session before `before` per symbol, from either store (bhavcopy preferred)."""
    columns = ["symbol", "date", "close", "volume"]
    bhav = read_prices(data_dir).filter(pl.col("series") == "EQ").select(columns)
    broker = read_broker_prices(data_dir).select(columns)
    both = pl.concat(
        [bhav.with_columns(pl.lit(0).alias("rank")), broker.with_columns(pl.lit(1).alias("rank"))]
    ).filter(pl.col("symbol").is_in(list(symbols)) & (pl.col("date") < before))
    return (
        both.sort("symbol", "date", "rank", descending=[False, True, False])
        .group_by("symbol", maintain_order=True)
        .first()
        .drop("rank")
    )


def _before_next_open(day: date, fetched_at: datetime) -> bool:
    return fetched_at < datetime.combine(day + timedelta(days=1), NEXT_OPEN, IST)


def fetch_broker_sessions(
    data_dir: Path,
    source: CandleSource,
    tokens: Mapping[str, str],
    symbols: Collection[str],
    sessions: Collection[date],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    min_coverage: float = MIN_COVERAGE,
) -> FetchReport:
    """Store as-traded candles for completed `sessions`, one request per symbol.

    Raises `MissingDataError` if any session ends up with candles for under `min_coverage` of
    the requested symbols (symbols without a token count as missing).
    """
    report = FetchReport()
    wanted = sorted(set(sessions))
    first, last = wanted[0], wanted[-1]
    if missing := sorted(s for s in symbols if s not in tokens):
        log.warning("not in the scrip master: %s", ", ".join(missing))
    known = sorted(s for s in symbols if s in tokens)
    stored = read_broker_prices(data_dir).filter(pl.col("date").is_in(wanted))
    have = set(zip(stored["symbol"], stored["date"], strict=True))
    to_fetch = [s for s in known if any((s, day) not in have for day in wanted)]
    anchors = {
        row["symbol"]: row for row in _anchors(data_dir, to_fetch, first).iter_rows(named=True)
    }

    frames = []
    for symbol in to_fetch:
        anchor = anchors.get(symbol)
        start = anchor["date"] if anchor else first
        fetched_at = now()
        rows = source.daily_candles(tokens[symbol], start, last)
        days = {*wanted, *([anchor["date"]] if anchor else [])}
        frame = candles_frame(
            rows, symbol=symbol, instrument=tokens[symbol], sessions=days, fetched_at=fetched_at
        )
        keep = frame.filter(pl.col("date").is_in(wanted))
        trusted = anchor is not None and _anchor_unchanged(symbol, frame, anchor, report)
        if not trusted:
            # Older candles may be adjusted; the newest is as traded only if fetched before the
            # next session could have opened (an ex-date takes effect at the open).
            newest = keep["date"].max() if not keep.is_empty() else None
            ok = isinstance(newest, date) and _before_next_open(newest, fetched_at)
            dropped = keep.filter(pl.col("date") != newest) if ok else keep
            if not dropped.is_empty():
                report.dropped[symbol] = dropped["date"].to_list()
            keep = keep.filter(pl.col("date") == newest) if ok else keep.clear()
        frames.append(keep)

    report.added = store_broker_prices(
        pl.concat(frames) if frames else pl.DataFrame(schema=BROKER_SCHEMA), data_dir
    )
    if report.restated:
        log.warning("SmartAPI restated history (split/bonus/correction): %s", report.restated)
    counts = read_broker_prices(data_dir).filter(
        pl.col("date").is_in(wanted) & pl.col("symbol").is_in(list(symbols))
    )
    total = len(set(symbols))
    for day in wanted:
        got = counts.filter(pl.col("date") == day).height
        if got < min_coverage * total:
            raise MissingDataError(f"{day}: SmartAPI candles for {got} of {total} symbols")
    return report


def _anchor_unchanged(
    symbol: str, frame: pl.DataFrame, anchor: dict[str, Any], report: FetchReport
) -> bool:
    refetched = frame.filter(pl.col("date") == anchor["date"])
    if refetched.is_empty():
        report.restated[symbol] = float("nan")  # anchor missing from the reply: cannot verify
        return False
    row = refetched.row(0, named=True)
    changed = pl.select(
        differs(
            pl.lit(row["close"]),
            pl.lit(anchor["close"]),
            pl.lit(row["volume"]),
            pl.lit(anchor["volume"]),
        )
    ).item()
    if changed:
        report.restated[symbol] = anchor["close"] / row["close"]
        return False
    return True
