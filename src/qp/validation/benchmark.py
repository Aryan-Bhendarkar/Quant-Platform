"""PROTECTED. The Nifty 50 total return index, from the niftyindices files the owner imported.

Only the `TR` folder is read: the price index is never a substitute. A file whose period starts on
or after the holdout is not opened, and rows from the holdout onward are dropped (CLAUDE.md rule 5).
"""

from __future__ import annotations

import csv
import re
from datetime import date, datetime
from pathlib import Path

import polars as pl

from qp.validation.holdout import holdout_start

VALUE_COLUMN = "Total Returns Index"
_PERIOD = re.compile(r"(\d{8})to\d{8}\.csv$")


class BenchmarkError(Exception):
    """The benchmark is not held or cannot be read."""


def _day(text: str, pattern: str) -> date:
    return datetime.strptime(text, pattern).date()  # noqa: DTZ007 (a calendar date)


def load_tri(data_dir: Path, index: str = "NIFTY_50") -> pl.DataFrame:
    """`date`, `value`, oldest first, strictly before the holdout."""
    folder = data_dir / "raw" / "index_history" / index / "TR"
    files = sorted(folder.glob("*.csv"))
    locked = holdout_start()
    values: dict[date, float] = {}
    for file in files:
        period = _PERIOD.search(file.name)
        if period is None:
            raise BenchmarkError(f"{file.name}: no period in the file name")
        if _day(period.group(1), "%d%m%Y") >= locked:
            continue
        with file.open(encoding="utf-8-sig", newline="") as handle:
            rows = csv.DictReader(handle)
            if VALUE_COLUMN not in (rows.fieldnames or []):
                raise BenchmarkError(f"{file.name}: no column {VALUE_COLUMN!r}")
            for row in rows:
                day = _day(row["Date"], "%d %b %Y")
                if day >= locked:
                    continue
                value = float(row[VALUE_COLUMN])
                if not value > 0 or values.get(day, value) != value:
                    raise BenchmarkError(f"{file.name}: bad or conflicting value on {day}")
                values[day] = value
    if not values:
        raise BenchmarkError(f"{index} total return index is not held in {folder}")
    days = sorted(values)
    return pl.DataFrame({"date": days, "value": [values[d] for d in days]})
