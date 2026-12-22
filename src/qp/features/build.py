"""Build the feature table for all research history.

Prices are read only through `qp.validation.holdout.research_prices` (nothing from the holdout).
Adjustment is injected as `adjust`, because research code may not import `qp.data` modules
(tests/test_holdout.py); the CLI passes `adjusted_prices` bound to the corporate actions.
The `asof` of that one call is the last research day: fine for the scale-free features here
(see `qp.features.compute`), wrong for any level feature.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from qp.features.compute import compute_wide, to_long
from qp.features.store import FOLDER, write_features
from qp.validation.holdout import research_prices

Adjust = Callable[[pl.DataFrame], pl.DataFrame]


@dataclass(frozen=True)
class BuildReport:
    rows: int
    symbols: int
    first_date: object
    last_date: object
    files: list[Path]


def build_features(data_dir: Path, adjust: Adjust) -> BuildReport:
    """Compute and write features for every EQ symbol in the research window.

    The table is written to a staging folder and swapped in at the end, so a crash leaves the
    previous table untouched. If `adjust` returns `security_key`, windows run on it."""
    raw = (
        research_prices(data_dir)
        .filter(pl.col("series") == "EQ")
        .select("date", "symbol", "series", "close", "volume", "turnover")
        .collect()
    )
    if raw.is_empty():
        raise ValueError("no EQ prices before the holdout")
    adjusted = adjust(raw)
    columns = ["symbol", "date", "adj_close", "turnover"]
    if "security_key" in adjusted.columns:
        columns.append("security_key")  # windows run on the company, so a rename is one series
    wide = compute_wide(adjusted.select(columns))
    final = data_dir / FOLDER
    staging_root = data_dir / "features_building"
    if staging_root.exists():
        shutil.rmtree(staging_root)  # left by a crashed build
    rows = 0
    for year in sorted(wide["date"].dt.year().unique().to_list()):
        part = to_long(wide.filter(pl.col("date").dt.year() == year))
        rows += part.height
        write_features(part, staging_root, replace=False)
    # swap: the old table stays whole until the new one is complete
    retired = data_dir / "features_old"
    if retired.exists():
        shutil.rmtree(retired)
    if final.exists():
        final.replace(retired)
    (staging_root / FOLDER).replace(final)
    shutil.rmtree(retired, ignore_errors=True)
    shutil.rmtree(staging_root, ignore_errors=True)
    files = sorted(final.glob("features_*.parquet"))
    return BuildReport(
        rows, wide["symbol"].n_unique(), wide["date"].min(), wide["date"].max(), files
    )
