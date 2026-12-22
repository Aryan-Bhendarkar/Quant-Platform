"""The `features` Parquet table and `FeatureView`.

Layout: `$QP_DATA_DIR/features/features_<year of date>.parquet`, columns symbol, date,
feature_name, value, version, as_of (UTC timestamp, see `qp.features.compute`).

`FeatureView.at(asof)` convention: a `datetime` must be timezone-aware and is used as is; a plain
`date` means 00:00 IST of that day, i.e. the decision taken before that day's open, so the close
of the previous session is visible and that day's own close is not. Rows are returned only when
`as_of <= asof`. When unsure, pass the date: it lags by a day.

The full store is tens of millions of rows: pass `symbols` and `feature_names` when only some are
needed. They are applied to the scan before anything is loaded (`None` means no filter).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, date, datetime, time
from pathlib import Path

import polars as pl

from qp.features.compute import CLOSE_KNOWN, IST_OFFSET

FOLDER = "features"


class AsOfError(ValueError):
    """An as_of that is naive, or a feature stamped before it could be known."""


def _bound(asof: date | datetime) -> datetime:
    if isinstance(asof, datetime):
        if asof.tzinfo is None:
            raise AsOfError("asof must be timezone-aware; pass a date for 00:00 IST")
        return asof.astimezone(UTC)
    return datetime.combine(asof, time(0, 0)).replace(tzinfo=UTC) - IST_OFFSET


def check_as_of(table: pl.DataFrame) -> None:
    """Raise if any row has `as_of` earlier than 16:30 IST of its own date."""
    earliest = (
        pl.col("date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
        + pl.duration(hours=CLOSE_KNOWN.hour, minutes=CLOSE_KNOWN.minute)
        - pl.duration(hours=5, minutes=30)
    )
    bad = table.filter(pl.col("as_of") < earliest).height
    if bad:
        raise AsOfError(f"{bad} feature rows are stamped before their close was known")


def write_features(table: pl.DataFrame, data_dir: Path, *, replace: bool = True) -> list[Path]:
    """Write `table` split by year of `date`. `replace` first removes older feature files."""
    check_as_of(table)
    folder = data_dir / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    if replace:
        for old in folder.glob("features_*.parquet"):
            old.unlink()
    written = []
    for year in sorted(table["date"].dt.year().unique().to_list()):
        target = folder / f"features_{year}.parquet"
        temporary = target.with_suffix(".tmp")
        table.filter(pl.col("date").dt.year() == year).write_parquet(temporary)
        temporary.replace(target)
        written.append(target)
    return written


class FeatureView:
    """Read access to a feature table that can only be asked 'what was known by asof'."""

    def __init__(self, frame: pl.DataFrame | pl.LazyFrame) -> None:
        self._frame = frame.lazy()

    @classmethod
    def open(cls, data_dir: Path) -> FeatureView:
        files = sorted((data_dir / FOLDER).glob("features_*.parquet"))
        if not files:
            raise FileNotFoundError(
                f"no feature files in {data_dir / FOLDER}: run `qp features build`"
            )
        return cls(pl.scan_parquet(files))

    def _known(
        self,
        asof: date | datetime,
        symbols: Collection[str] | None,
        feature_names: Collection[str] | None,
    ) -> pl.LazyFrame:
        rows = self._frame.filter(
            pl.col("as_of") <= pl.lit(_bound(asof), dtype=pl.Datetime("us", "UTC"))
        )
        if symbols is not None:
            rows = rows.filter(pl.col("symbol").is_in(list(symbols)))
        if feature_names is not None:
            rows = rows.filter(pl.col("feature_name").is_in(list(feature_names)))
        return rows

    def at(
        self,
        asof: date | datetime,
        *,
        symbols: Collection[str] | None = None,
        feature_names: Collection[str] | None = None,
    ) -> pl.DataFrame:
        """Every row with `as_of <= asof` (see the module docstring for what a date means)."""
        return self._known(asof, symbols, feature_names).collect()

    def latest(
        self,
        asof: date | datetime,
        *,
        symbols: Collection[str] | None = None,
        feature_names: Collection[str] | None = None,
    ) -> pl.DataFrame:
        """The newest known row per symbol and feature."""
        return (
            self._known(asof, symbols, feature_names)
            .sort("date")
            .group_by("symbol", "feature_name", maintain_order=True)
            .last()
            .select("symbol", "date", "feature_name", "value", "version", "as_of")
            .collect()
        )
