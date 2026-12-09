"""The `prices_daily` Parquet store, one file per year, and the raw files it came from."""

import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from qp.data.bhavcopy import SCHEMA, parse

KEY = ["date", "symbol", "series"]


class ConflictError(Exception):
    """A stored day differs from the new file. History is never silently overwritten."""


def _year_file(data_dir: Path, year: int) -> Path:
    return data_dir / "prices_daily" / f"year={year}" / "prices.parquet"


def read_prices(data_dir: Path) -> pl.DataFrame:
    files = sorted((data_dir / "prices_daily").glob("year=*/prices.parquet"))
    if not files:
        return pl.DataFrame(schema=SCHEMA)
    return pl.concat([pl.read_parquet(file, hive_partitioning=False) for file in files])


def has_day(data_dir: Path, day: date) -> bool:
    target = _year_file(data_dir, day.year)
    if not target.exists():
        return False
    dates = pl.read_parquet(target, columns=["date"], hive_partitioning=False)["date"]
    return bool((dates == day).any())


def import_file(path: Path, data_dir: Path) -> int:
    """Add one bhavcopy to the store. Returns rows added: 0 if the day is already stored."""
    new = parse(path).sort(KEY)
    day: date = new["date"][0]
    target = _year_file(data_dir, day.year)
    stored = (
        pl.read_parquet(target, hive_partitioning=False)
        if target.exists()
        else pl.DataFrame(schema=SCHEMA)
    )
    same_day = stored.filter(pl.col("date") == day).sort(KEY)
    if not same_day.is_empty():
        if same_day.equals(new):
            return 0
        raise ConflictError(
            f"{day} is already stored and {path.name} differs; the stored data was kept"
        )

    _keep_raw(path, data_dir, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    pl.concat([stored, new]).sort(KEY).write_parquet(temporary)
    os.replace(temporary, target)  # atomic: a crash leaves the old file intact
    return new.height


def _keep_raw(path: Path, data_dir: Path, day: date) -> None:
    """Copy the source file unchanged and record where it came from."""
    content = path.read_bytes()
    folder = data_dir / "raw" / "bhavcopy" / str(day.year)
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / path.name
    if kept.exists() and kept.read_bytes() != content:
        raise ConflictError(f"a different raw file named {path.name} is already stored")
    kept.write_bytes(content)
    record = {
        "file": path.name,
        "date": day.isoformat(),
        "sha256": hashlib.sha256(content).hexdigest(),
        "imported_at": datetime.now(UTC).isoformat(),
    }
    with (data_dir / "raw" / "bhavcopy" / "manifest.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
