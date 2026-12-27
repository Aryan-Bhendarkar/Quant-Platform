"""Build the feature table for all research history.

Prices are read only through `qp.validation.holdout.research_prices` (nothing from the holdout).
Adjustment is injected as `adjust`, because research code may not import `qp.data` modules
(tests/test_holdout.py); the CLI passes `adjusted_prices` bound to the corporate actions.
The `asof` of that one call is the last research day: fine for the scale-free features here
(see `qp.features.compute`), wrong for any level feature.

EQ, BE and BZ rows feed the windows, EQ days give the output rows. `research_prices` returns every
stored series, and the adjustment works per company and date whatever the series, so BE/BZ closes
come out on the same adjusted scale as EQ ones. The session list is every date with an EQ, BE or
BZ row in the store. A special gold-ETF Sunday session (2010-05-16, 2012-11-11) is in it, so every
share spends one of its allowed missing sessions there.

One build at a time: `build_features` holds `features.lock` in the data folder from start to end,
because builds share the staging folder and the swap. The staged files are counted against what was
computed before they are swapped in.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import polars as pl
from filelock import FileLock

from qp.features.compute import compute_wide, to_long
from qp.features.store import ACTIONS_TABLE, FOLDER, STAMP, actions_digest, write_features
from qp.validation.holdout import research_prices

Adjust = Callable[[pl.DataFrame], pl.DataFrame]
EQUITY_SERIES = ("EQ", "BE", "BZ")
LOCK_NAME = "features.lock"


class BuildError(RuntimeError):
    """The staged table is not the one that was computed; nothing was swapped in."""


@dataclass(frozen=True)
class BuildReport:
    rows: int
    symbols: int
    first_date: object
    last_date: object
    files: list[Path]


def _check_staging(folder: Path, expected: dict[int, int]) -> None:
    """Raise unless `folder` holds exactly the expected years, each with its number of rows."""
    if not expected:
        raise BuildError("no feature rows: every window is still in warm-up")
    found = {
        int(file.stem.removeprefix("features_")): int(
            pl.scan_parquet(file).select(pl.len()).collect().item()
        )
        for file in folder.glob("features_*.parquet")
    }
    wrong = sorted(y for y in expected.keys() | found.keys() if expected.get(y) != found.get(y))
    if wrong:
        detail = ", ".join(f"{y}: {found.get(y)} rows, not {expected.get(y)}" for y in wrong)
        raise BuildError(f"the new feature table is not complete, the old one is kept ({detail})")


def build_features(
    data_dir: Path, adjust: Adjust, *, actions: pl.DataFrame | None = None
) -> BuildReport:
    """Compute and write features for every EQ symbol in the research window.

    `actions` is the corporate-action table `adjust` applies; left out, the stored one is taken to
    be it. Its digest is kept with the features so that a later change to it is noticed
    (`qp.features.store`).

    Raises `filelock.Timeout` at once if another build holds the lock."""
    with FileLock(data_dir / LOCK_NAME, timeout=0):
        return _build(data_dir, adjust, actions)


def _digest_of(data_dir: Path, actions: pl.DataFrame | None) -> str | None:
    """The digest of `actions`, else of the stored table; None when there is neither."""
    if actions is not None:
        return actions_digest(actions)
    stored = data_dir / ACTIONS_TABLE
    return actions_digest(pl.scan_parquet(stored)) if stored.is_file() else None


def _build(data_dir: Path, adjust: Adjust, actions: pl.DataFrame | None) -> BuildReport:
    """The build itself; the caller holds the lock.

    The table is written to a staging folder and swapped in at the end, so a crash leaves the
    previous table untouched; if the swap itself fails, the previous table is put back. If
    `adjust` returns `security_key`, windows run on it."""
    final = data_dir / FOLDER
    retired = data_dir / "features_old"
    if retired.exists() and not final.exists():
        retired.replace(final)  # a build was killed between the two renames of the swap
    digest = _digest_of(data_dir, actions)  # before the prices: a change after this reads stale
    raw = (
        research_prices(data_dir)
        .filter(pl.col("series").is_in(EQUITY_SERIES))
        .select("date", "symbol", "series", "close", "volume", "turnover")
        .collect()
    )
    if raw.filter(pl.col("series") == "EQ").is_empty():
        raise ValueError("no EQ prices before the holdout")
    adjusted = adjust(raw)
    columns = ["symbol", "date", "series", "adj_close", "turnover"]
    if "security_key" in adjusted.columns:
        columns.append("security_key")  # windows run on the company, so a rename is one series
    if "price_break" in adjusted.columns:
        columns.append("price_break")  # a listed demerger
    wide = compute_wide(adjusted.select(columns), raw["date"].unique().to_list())
    staging_root = data_dir / "features_building"
    if staging_root.exists():
        shutil.rmtree(staging_root)  # left by a crashed build
    rows: dict[int, int] = {}
    for year in sorted(wide["date"].dt.year().unique().to_list()):
        part = to_long(wide.filter(pl.col("date").dt.year() == year))
        if part.is_empty():
            continue  # a year of warm-up only: no file
        rows[year] = part.height
        write_features(part, staging_root, replace=False)
    _check_staging(staging_root / FOLDER, rows)
    if digest is not None:
        (staging_root / FOLDER / STAMP).write_text(digest, encoding="utf-8")
    # swap: the old table stays whole until the new one is complete
    if retired.exists():
        shutil.rmtree(retired)
    if final.exists():
        final.replace(retired)
    try:
        (staging_root / FOLDER).replace(final)
    except BaseException:
        if retired.exists():
            retired.replace(final)
        raise
    shutil.rmtree(retired, ignore_errors=True)
    shutil.rmtree(staging_root, ignore_errors=True)
    files = sorted(final.glob("features_*.parquet"))
    return BuildReport(
        sum(rows.values()), wide["symbol"].n_unique(), wide["date"].min(), wide["date"].max(), files
    )
