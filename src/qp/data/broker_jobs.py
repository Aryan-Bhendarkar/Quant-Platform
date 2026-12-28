"""SmartAPI daily fallback for the `market_data` step (ADR 0013).

SmartAPI rewrites earlier candles once a split, bonus, rights issue or demerger goes ex, so a
candle is the price traded on its date only if no such event took effect between its session and
the fetch. Each request therefore also covers the symbol's **anchor**: the last session already
stored for it (broker or bhavcopy). If the re-fetched anchor equals the stored one, nothing was
restated and every new candle is as traded. If it differs (or there is no recent anchor), the
adjustment may already apply to every candle in the reply, so nothing is stored for that symbol;
those sessions wait for the bhavcopy.
"""

import logging
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from qp.data.calendar import IST
from qp.data.smartapi import (
    BROKER_SCHEMA,
    FINAL_AFTER,
    SmartApiError,
    candles_frame,
    differs,
    read_broker_prices,
    store_broker_prices,
)
from qp.data.store import scan_prices
from qp.data.update import MissingDataError
from qp.validation import guard

DAILY_TOP_N = 250  # about 7.5 minutes at the documented 2,000 candle requests per hour
MIN_COVERAGE = 0.9  # share of requested symbols that must have a candle for a session
MAX_FETCH_SECONDS = 15 * 60  # stop starting requests after this; the run's timeout is 30 min
MAX_CONSECUTIVE_FAILURES = 10  # the API is refusing us: stop instead of waiting on retries
MAX_ANCHOR_AGE = timedelta(days=15)  # older anchors are not used (and keep requests short)
log = logging.getLogger("qp.data.broker")


class CandleSource(Protocol):
    def daily_candles(self, token: str, start: date, end: date) -> list[list[Any]]: ...


@dataclass
class FetchReport:
    added: int = 0
    restated: dict[str, float] = field(default_factory=dict)  # symbol -> stored/fetched anchor
    dropped: dict[str, list[date]] = field(default_factory=dict)  # sessions not trusted
    failed: dict[str, str] = field(default_factory=dict)  # symbol -> error
    deferred: list[date] = field(default_factory=list)  # close may not be final yet: try later


def daily_symbols(
    data_dir: Path, etfs: Iterable[str], *, on_or_before: date, top_n: int = DAILY_TOP_N
) -> list[str]:
    """Allowed ETFs plus the `top_n` EQ stocks by traded value on the latest bhavcopy day on or
    before `on_or_before` (never a later day)."""
    guard.require_years(data_dir / "prices_daily", "daily_symbols")
    eq = scan_prices(data_dir).filter((pl.col("series") == "EQ") & (pl.col("date") <= on_or_before))
    prices = eq.filter(pl.col("date") == pl.col("date").max()).collect()
    if prices.is_empty():
        raise MissingDataError(
            f"no stored bhavcopy on or before {on_or_before} to choose daily symbols from"
        )
    latest = prices.filter(pl.col("date") == pl.col("date").max())
    top = latest.sort("turnover", descending=True).head(top_n)["symbol"].to_list()
    # ETFs first, then by traded value: the order the time budget fetches them in
    chosen = list(dict.fromkeys([*etfs, *top]))
    log.info("daily symbols: %d from the bhavcopy of %s", len(chosen), latest["date"][0])
    return chosen


def _anchors(data_dir: Path, symbols: Collection[str], before: date) -> pl.DataFrame:
    """Last stored session before `before` per symbol, from either store (bhavcopy preferred)."""
    columns = ["symbol", "date", "close", "volume"]
    bhav = (
        scan_prices(data_dir)
        .filter(
            (pl.col("series") == "EQ")
            & (pl.col("date") < before)
            & (pl.col("date") >= before - MAX_ANCHOR_AGE)
        )
        .select(columns)
        .collect()
    )
    broker = read_broker_prices(data_dir).select(columns)
    both = pl.concat(
        [bhav.with_columns(pl.lit(0).alias("rank")), broker.with_columns(pl.lit(1).alias("rank"))]
    ).filter(
        pl.col("symbol").is_in(list(symbols))
        & (pl.col("date") < before)
        & (pl.col("date") >= before - MAX_ANCHOR_AGE)
    )
    return (
        both.sort("symbol", "date", "rank", descending=[False, True, False])
        .group_by("symbol", maintain_order=True)
        .first()
        .drop("rank")
    )


def _final(day: date, fetched_at: datetime) -> bool:
    """Whether the official close of `day` can be taken as final at `fetched_at`."""
    return fetched_at >= datetime.combine(day, FINAL_AFTER, IST)


def fetch_broker_sessions(
    data_dir: Path,
    source: CandleSource,
    tokens: Mapping[str, str],
    symbols: Collection[str],
    sessions: Collection[date],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    min_coverage: float = MIN_COVERAGE,
    clock: Callable[[], float] = time.monotonic,
) -> FetchReport:
    """Store as-traded candles for completed `sessions`, one request per symbol.

    Raises `MissingDataError` if any session ends up with candles for under `min_coverage` of
    the requested symbols (symbols without a token count as missing).
    """
    report = FetchReport()
    started = now()
    report.deferred = sorted(day for day in set(sessions) if not _final(day, started))
    wanted = sorted(set(sessions) - set(report.deferred))
    if not wanted:
        return report
    first, last = wanted[0], wanted[-1]
    if missing := sorted(s for s in symbols if s not in tokens):
        log.warning("not in the scrip master: %s", ", ".join(missing))
    known = [s for s in dict.fromkeys(symbols) if s in tokens]  # keep the priority order
    stored = read_broker_prices(data_dir).filter(pl.col("date").is_in(wanted))
    have = set(zip(stored["symbol"], stored["date"], strict=True))
    to_fetch = [s for s in known if any((s, day) not in have for day in wanted)]
    anchors = {
        row["symbol"]: row for row in _anchors(data_dir, to_fetch, first).iter_rows(named=True)
    }

    frames = []
    budget_start, failures_in_a_row = clock(), 0
    for symbol in to_fetch:
        if clock() - budget_start > MAX_FETCH_SECONDS:
            report.failed[symbol] = "time budget used up; fetched on a later run"
            continue
        if failures_in_a_row >= MAX_CONSECUTIVE_FAILURES:
            report.failed[symbol] = "stopped after repeated request failures"
            continue
        anchor = anchors.get(symbol)
        start = anchor["date"] if anchor else first
        days = {*wanted, *([anchor["date"]] if anchor else [])}
        try:
            rows = source.daily_candles(tokens[symbol], start, last)
            frame = candles_frame(
                rows, symbol=symbol, instrument=tokens[symbol], sessions=days, fetched_at=now()
            )
        except SmartApiError as error:  # one symbol's failure only costs coverage
            report.failed[symbol] = str(error)
            failures_in_a_row += 1
            continue
        failures_in_a_row = 0
        keep = frame.filter(pl.col("date").is_in(wanted))
        if anchor is None or not _anchor_unchanged(symbol, frame, anchor, report):
            # The adjustment may already apply to every candle in this reply: store none.
            if not keep.is_empty():
                report.dropped[symbol] = keep["date"].to_list()
            continue
        frames.append(keep)

    report.added = store_broker_prices(
        pl.concat(frames) if frames else pl.DataFrame(schema=BROKER_SCHEMA), data_dir
    )
    if report.restated:
        log.warning("SmartAPI restated history (split/bonus/correction): %s", report.restated)
    if report.failed:
        log.warning("SmartAPI requests failed: %s", report.failed)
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
