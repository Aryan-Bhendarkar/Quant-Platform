"""NSE's daily price band list (the gap left open in P1-11).

`sec_list_DDMMYYYY.csv` gives each security's band in per cent, or "No Band" (stocks with
derivatives, whose dynamic band this file does not state). Only main-board series with a numeric
band are returned: an absent name means "unknown", and order pricing treats it as such.

Which session a file first applies to is unverified, so `load` uses the newest file dated on or
before the day asked about, and nothing older than `MAX_AGE_DAYS`. History starts with the first
file captured: there are no earlier bands.
"""

import csv
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Final

from qp.data import nse_web
from qp.data.third_party import Transport

URL: Final = "https://nsearchives.nseindia.com/content/equities/{name}"
NAME: Final = "sec_list_{day:%d%m%Y}.csv"
COLUMNS: Final = ["Symbol", "Series", "Security Name", "Band", "Remarks"]
MAIN_BOARD: Final = ("EQ", "BE", "BZ")
NO_BAND: Final = "No Band"
MIN_ROWS: Final = 1000  # main-board rows; the file of 2026-12-30 had about 3,000
MAX_AGE_DAYS: Final = 7
_FILE: Final = re.compile(r"sec_list_(\d{2})(\d{2})(\d{4})\.csv")
_PERCENT: Final = 100


class PriceBandError(Exception):
    """The band list is missing columns, contradicts itself or is cut short."""


def read(path: Path) -> dict[str, Decimal]:
    """Symbol to band as a fraction (0.05 for 5%)."""
    reader = csv.DictReader(StringIO(path.read_text(encoding="utf-8-sig")))
    if reader.fieldnames != COLUMNS:
        raise PriceBandError(f"{path.name}: the header must be {','.join(COLUMNS)}")
    out: dict[str, Decimal] = {}
    seen: set[str] = set()
    for row in reader:
        if None in row or any(row[column] is None for column in COLUMNS):
            raise PriceBandError(f"{path.name}: a row has the wrong number of fields")
        symbol, series = row["Symbol"].strip(), row["Series"].strip()
        if series not in MAIN_BOARD:
            continue
        if symbol in seen:
            raise PriceBandError(f"{path.name}: {symbol} appears twice")
        seen.add(symbol)
        text = row["Band"].strip()
        if text == NO_BAND:
            continue
        try:
            band = Decimal(text)
        except InvalidOperation as error:
            raise PriceBandError(f"{path.name}: {symbol}: not a band: {text!r}") from error
        if not 0 < band <= _PERCENT:
            raise PriceBandError(f"{path.name}: {symbol}: not a band: {text!r}")
        out[symbol] = band / _PERCENT
    if len(seen) < MIN_ROWS:
        raise PriceBandError(f"{path.name}: only {len(seen)} main-board rows")
    return out


def fetch(transport: Transport, data_dir: Path, day: date) -> Path:
    """The list dated `day`, from the cache or one paced request (ADR 0017). A file that does
    not read is not kept."""
    name = NAME.format(day=day)

    def check(partial: Path) -> None:
        read(partial)

    return nse_web.fetch(transport, URL.format(name=name), data_dir, name=name, check=check)


def load(data_dir: Path, day: date) -> dict[str, Decimal]:
    """The bands to use on `day`; empty if no recent enough list is held."""
    held: list[tuple[date, Path]] = []
    for path in nse_web.raw_dir(data_dir).glob("sec_list_*.csv"):
        if match := _FILE.fullmatch(path.name):
            found = date(int(match[3]), int(match[2]), int(match[1]))
            if day - timedelta(days=MAX_AGE_DAYS) <= found <= day:
                held.append((found, path))
    return read(max(held)[1]) if held else {}
