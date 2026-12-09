"""SmartAPI jobs: the daily fallback for `market_data` and the history backfill (ADR 0013)."""

import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from qp.data.smartapi import (
    BROKER_SCHEMA,
    MAX_DAYS_PER_REQUEST,
    candles_frame,
    read_broker_prices,
    store_broker_prices,
)
from qp.data.store import read_prices
from qp.data.update import MissingDataError

DAILY_TOP_N = 250  # about 7.5 minutes at the documented 2,000 candle requests per hour
MIN_COVERAGE = 0.9  # share of requested symbols that must have a candle for a session
MAX_DAYS = MAX_DAYS_PER_REQUEST
PROGRESS_FILE = Path("raw") / "smartapi" / "backfill_done.txt"
log = logging.getLogger("qp.data.broker")


class CandleSource(Protocol):
    def daily_candles(self, token: str, start: date, end: date) -> list[list[Any]]: ...


def daily_symbols(data_dir: Path, etfs: Iterable[str], top_n: int = DAILY_TOP_N) -> list[str]:
    """Allowed ETFs plus the `top_n` EQ stocks by traded value on the latest bhavcopy day."""
    prices = read_prices(data_dir).filter(pl.col("series") == "EQ")
    if prices.is_empty():
        raise MissingDataError("no stored prices to choose daily symbols from; import a bhavcopy")
    latest = prices.filter(pl.col("date") == pl.col("date").max())
    top = latest.sort("turnover", descending=True).head(top_n)["symbol"].to_list()
    return sorted({*top, *etfs})


def _fetch(
    source: CandleSource,
    tokens: Mapping[str, str],
    symbol: str,
    start: date,
    end: date,
) -> pl.DataFrame:
    rows = source.daily_candles(tokens[symbol], start, end)
    days = {start + timedelta(days=n) for n in range((end - start).days + 1)}
    return candles_frame(
        rows, symbol=symbol, instrument=tokens[symbol], sessions=days, fetched_at=datetime.now(UTC)
    )


def fetch_broker_sessions(
    data_dir: Path,
    source: CandleSource,
    tokens: Mapping[str, str],
    symbols: Collection[str],
    sessions: Collection[date],
) -> int:
    """Store candles for `sessions` (all completed), one request per symbol. Returns rows added.

    Raises `MissingDataError` if any session ends up with candles for under 90% of the symbols.
    """
    known = sorted(s for s in symbols if s in tokens)
    if missing := sorted(set(symbols) - set(known)):
        log.warning("not in the scrip master: %s", ", ".join(missing))
    stored = read_broker_prices(data_dir).filter(pl.col("date").is_in(list(sessions)))
    have = set(zip(stored["symbol"], stored["date"], strict=True))
    start, end = min(sessions), max(sessions)
    frames = [
        _fetch(source, tokens, symbol, start, end)
        for symbol in known
        if any((symbol, day) not in have for day in sessions)
    ]
    added = store_broker_prices(
        pl.concat(frames) if frames else pl.DataFrame(schema=BROKER_SCHEMA), data_dir
    )
    counts = read_broker_prices(data_dir).filter(
        pl.col("date").is_in(list(sessions)) & pl.col("symbol").is_in(known)
    )
    for day in sorted(sessions):
        got = counts.filter(pl.col("date") == day).height
        if got < MIN_COVERAGE * len(known):
            raise MissingDataError(f"{day}: SmartAPI candles for {got} of {len(known)} symbols")
    return added


@dataclass
class BackfillReport:
    rows_added: int = 0
    requests: int = 0
    unknown: list[str] = field(default_factory=list)


def _chunks(start: date, end: date) -> list[tuple[date, date]]:
    chunks, first = [], start
    while first <= end:
        last = min(first + timedelta(days=MAX_DAYS - 1), end)
        chunks.append((first, last))
        first = last + timedelta(days=1)
    return chunks


def backfill(
    data_dir: Path,
    source: CandleSource,
    tokens: Mapping[str, str],
    symbols: Iterable[str],
    *,
    start: date,
    end: date,
    batch: int = 25,
) -> BackfillReport:
    """Fetch history in chunks of at most 2,000 days. Safe to stop and re-run: finished
    (symbol, chunk) pairs are recorded only after their rows are stored, and skipped next time.
    `end` must be a completed session."""
    progress = data_dir / PROGRESS_FILE
    progress.parent.mkdir(parents=True, exist_ok=True)
    done = set(progress.read_text(encoding="utf-8").splitlines()) if progress.exists() else set()
    report = BackfillReport()
    pending: list[pl.DataFrame] = []
    pending_keys: list[str] = []

    def flush() -> None:
        if pending:
            report.rows_added += store_broker_prices(pl.concat(pending), data_dir)
        with progress.open("a", encoding="utf-8") as file:
            file.writelines(f"{key}\n" for key in pending_keys)
        pending.clear()
        pending_keys.clear()

    for symbol in sorted(set(symbols)):
        if symbol not in tokens:
            report.unknown.append(symbol)
            continue
        for first, last in _chunks(start, end):
            key = f"{symbol}|{first}|{last}"
            if key in done:
                continue
            pending.append(_fetch(source, tokens, symbol, first, last))
            pending_keys.append(key)
            report.requests += 1
        if len(pending_keys) >= batch:
            flush()
            log.info("backfill: stored up to %s (%d requests)", symbol, report.requests)
    flush()
    return report
