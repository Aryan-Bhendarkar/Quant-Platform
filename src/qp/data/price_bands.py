"""NSE's daily price band list (the gap left open in P1-11).

`sec_list_DDMMYYYY.csv` gives each security's band in per cent, or "No Band" (stocks with
derivatives, whose dynamic band this file does not state, and most ETFs). Only main-board series
with a numeric band are returned: an absent name means "unknown", and order pricing treats it as
such.

Which session a file first applies to is unverified, so `load` gives a file to a day only if
both the file's date and the day we downloaded it are earlier, the rule `risk_flags` uses: a
replay then sees what the live run saw. Nothing older than `MAX_AGE_DAYS` is used. History starts
with the first file captured: there are no earlier bands.
"""

import csv
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Final

from qp.data import nse_web
from qp.data.calendar import IST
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


def fetch(transport: Transport, data_dir: Path, day: date, *, now: datetime | None = None) -> Path:
    """The list dated `day`, from the cache or one paced request (ADR 0017). A file that does
    not read is not kept."""
    name = NAME.format(day=day)

    def check(partial: Path) -> None:
        read(partial)

    url = URL.format(name=name)
    return nse_web.fetch(transport, url, data_dir, name=name, now=now, check=check)


def _retrieved(data_dir: Path) -> dict[str, date]:
    """File name to the IST day it was first downloaded, from the download manifest."""
    path = nse_web.manifest_path(data_dir)
    if not path.exists():
        return {}
    days: dict[str, date] = {}
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if _FILE.fullmatch(row["path"]):
                    got = datetime.fromisoformat(row["retrieved_at"]).astimezone(IST).date()
                    days[row["path"]] = min(got, days.get(row["path"], got))
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as error:
        raise PriceBandError(f"{path.name} is unreadable: {error}") from error
    return days


def load(data_dir: Path, day: date) -> dict[str, Decimal]:
    """The bands usable on `day`; empty if no recent enough list was held before it."""
    held: list[tuple[date, str]] = []
    for name, got in _retrieved(data_dir).items():
        match = _FILE.fullmatch(name)
        assert match is not None  # `_retrieved` keeps only these
        listed = date(int(match[3]), int(match[2]), int(match[1]))
        usable = max(listed, got) < day and listed >= day - timedelta(days=MAX_AGE_DAYS)
        if usable and nse_web.cached(data_dir, name):
            held.append((listed, name))
    return read(nse_web.raw_dir(data_dir) / max(held)[1]) if held else {}
