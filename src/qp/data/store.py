"""The `prices_daily` Parquet store, one file per year, and the raw files it came from."""

import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from qp.data.bhavcopy import SCHEMA, SOURCE, parse
from qp.validation import guard

KEY = ["date", "symbol", "series"]
PRICE_TOLERANCE = 0.01  # rupees: two copies of the same bhavcopy row agree to the paisa
VOLUME_TOLERANCE = 1  # shares


class ConflictError(Exception):
    """A stored day differs from the new file. History is never silently overwritten."""


def _year_file(data_dir: Path, year: int) -> Path:
    return data_dir / "prices_daily" / f"year={year}" / "prices.parquet"


def _scan_year(file: Path) -> pl.LazyFrame:
    frame = pl.scan_parquet(file, hive_partitioning=False)
    if "source" not in frame.collect_schema().names():
        # files written before ADR 0014 hold only official bhavcopy rows imported by hand
        frame = frame.with_columns(pl.lit(SOURCE).alias("source"))
    return frame.select(list(SCHEMA))


def scan_prices(data_dir: Path) -> pl.LazyFrame:
    """Every stored year, lazily: filter by date before collecting (history is millions of rows).

    For ingestion and data checks only. The store holds sessions on and after the locked
    holdout's start; research loads prices through `qp.validation.holdout.research_prices`,
    never through this function, which refuses them (`guard.OPERATIONAL`)."""
    guard.require_years(data_dir / "prices_daily", "scan_prices")
    return _scan_all(data_dir)


def _scan_all(data_dir: Path) -> pl.LazyFrame:
    files = sorted((data_dir / "prices_daily").glob("year=*/prices.parquet"))
    if not files:
        return pl.LazyFrame(schema=SCHEMA)
    return pl.concat([_scan_year(file) for file in files])


def read_prices(data_dir: Path) -> pl.DataFrame:
    guard.require_years(data_dir / "prices_daily", "read_prices")
    return _scan_all(data_dir).collect()


def read_year(data_dir: Path, year: int) -> pl.DataFrame:
    if year >= guard.holdout_start().year:
        guard.require_operational(f"read_year({year})")
    target = _year_file(data_dir, year)
    return _scan_year(target).collect() if target.exists() else pl.DataFrame(schema=SCHEMA)


def write_year(data_dir: Path, year: int, frame: pl.DataFrame) -> None:
    """Replace one year file atomically. Callers keep every stored row (history is append-only)."""
    if not frame.filter(pl.col("date").dt.year() != year).is_empty():
        raise ValueError(f"rows outside {year} given for the {year} file")
    if frame.select(KEY).is_duplicated().any():
        raise ValueError(f"duplicate date, symbol and series in {year}")
    target = _year_file(data_dir, year)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    frame.select(list(SCHEMA)).sort(KEY).write_parquet(temporary)
    os.replace(temporary, target)  # atomic: a crash leaves the old file intact


def has_day(data_dir: Path, day: date) -> bool:
    target = _year_file(data_dir, day.year)
    if not target.exists():
        return False
    dates = pl.read_parquet(target, columns=["date"], hive_partitioning=False)["date"]
    return bool((dates == day).any())


def import_file(path: Path, data_dir: Path) -> int:
    """Add one bhavcopy to the store. Returns rows added: 0 if the day is already stored with
    the same values (from any source)."""
    new = parse(path).sort(KEY)
    day: date = new["date"][0]
    stored = read_year(data_dir, day.year)
    same_day = stored.filter(pl.col("date") == day).sort(KEY)
    if not same_day.is_empty():
        if (same_day["source"] == SOURCE).any():
            if same_day.drop("source").equals(new.drop("source")):
                return 0
            raise ConflictError(
                f"{day} is already stored and {path.name} differs; the stored data was kept"
            )
        # a third-party day: the official file replaces it only if it confirms every stored row
        _confirm_third_party(same_day, new, path.name)

    _keep_raw(path, data_dir, day)
    write_year(data_dir, day.year, pl.concat([stored.filter(pl.col("date") != day), new]))
    return new.height


def _confirm_third_party(stored: pl.DataFrame, new: pl.DataFrame, name: str) -> None:
    """Every stored third-party row must be in the official file with equal prices and volume.
    The official file may hold more rows (series that third-party copies leave out)."""
    columns = ["open", "high", "low", "close", "volume"]
    day, source = stored["date"][0], stored["source"][0]
    joined = stored.select(*KEY, *columns).join(
        new.select(*KEY, *columns), on=KEY, how="left", suffix="_new"
    )
    if missing := joined.filter(pl.col("close_new").is_null()).height:
        raise ConflictError(
            f"{day}: {missing} stored {source} rows are not in {name}; the stored data was kept"
        )
    price_off = pl.any_horizontal(
        (pl.col(c) - pl.col(f"{c}_new")).abs() > PRICE_TOLERANCE for c in columns[:4]
    )
    volume_off = (pl.col("volume") - pl.col("volume_new")).abs() > VOLUME_TOLERANCE
    if differing := joined.filter(price_off | volume_off).height:
        raise ConflictError(
            f"{day}: {differing} of {joined.height} stored {source} rows differ from {name}; "
            "the stored data was kept"
        )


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
