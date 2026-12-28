"""The `features` Parquet table and `FeatureView`.

Layout: `$QP_DATA_DIR/features/features_<year of date>.parquet`, columns symbol, date,
feature_name, value, version, as_of (UTC timestamp, see `qp.features.compute`).

`FeatureView.at(asof)` convention: a `datetime` must be timezone-aware and is used as is; a plain
`date` means 00:00 IST of that day, i.e. the decision taken before that day's open, so the close
of the previous session is visible and that day's own close is not. Rows are returned only when
`as_of <= asof`. When unsure, pass the date: it lags by a day.

The full store is tens of millions of rows: pass `symbols` and `feature_names` when only some are
needed. They are applied to the scan before anything is loaded (`None` means no filter).

`FeatureView.open` refuses a table built by another `FEATURE_VERSION`: the same feature name means
something else there. It also refuses one built before the applied splits and bonuses or the listed
demergers in the corporate-action table last changed (`qp data actions` without a rebuild), known by
the digest the build leaves in `STAMP`; a table without a stamp is refused if the action table's
file is newer, and a stamped one if the action table is gone. The stamp covers the action table
only: a rebuilt symbol history or changed prices are not noticed.
Rebuild with `qp features build`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import polars as pl

from qp.features.compute import CLOSE_KNOWN, FEATURE_VERSION, IST_OFFSET
from qp.validation.guard import research_end
from qp.validation.holdout import HoldoutError, holdout_start

FOLDER = "features"
STAMP = "built_from_actions.sha256"
# qp.data.corporate_actions.TABLE_NAME, restated: research code may not import it (a test pins it)
ACTIONS_TABLE = Path("reference") / "corporate_actions.parquet"


class AsOfError(ValueError):
    """An as_of that is naive, or a feature stamped before it could be known."""


class FeatureVersionError(ValueError):
    """The stored table was built by another version of the feature definitions."""


class StaleFeaturesError(ValueError):
    """The stored table is older than the corporate actions it should be adjusted for."""


def actions_digest(actions: pl.DataFrame | pl.LazyFrame) -> str:
    """A fingerprint of the rows of the action table that change a stored feature: applied splits
    and bonuses and listed demergers before the holdout. Dividends and rows never applied do not."""
    adjusting = (
        (pl.col("status") == "applied")
        & pl.col("kind").is_in(["split", "bonus"])
        & pl.col("factor").is_not_null()
    )
    breaking = (pl.col("status") == "listed") & (pl.col("kind") == "demerger")
    rows = (
        actions.lazy()
        .filter((adjusting | breaking) & (pl.col("ex_date") < holdout_start()))
        .select("symbol", "ex_date", "kind", "factor")
        .sort("symbol", "ex_date", "kind", "factor")
        .collect()
        .rows()
    )
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()


def stale_reason(data_dir: Path) -> str:
    """Why the stored features are behind the action table, or "" if they are not (or there are
    no features, or neither a table nor a stamp, to compare)."""
    table, folder = data_dir / ACTIONS_TABLE, data_dir / FOLDER
    files = list(folder.glob("features_*.parquet"))
    stamp = folder / STAMP
    if not files or not (table.is_file() or stamp.is_file()):
        return ""
    if not table.is_file():
        return (
            f"{table} is gone, but the features in {folder} were built from it: run "
            "`qp data actions`, then `qp features build`"
        )
    if stamp.is_file():
        stale = stamp.read_text(encoding="utf-8").strip() != actions_digest(pl.scan_parquet(table))
    else:
        stale = table.stat().st_mtime > min(file.stat().st_mtime for file in files)
    if not stale:
        return ""
    return (
        f"the features in {folder} were built before the splits, bonuses or demergers in {table} "
        "last changed: run `qp features build`"
    )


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
        (folder / STAMP).unlink(missing_ok=True)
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
        years = [int(file.stem.removeprefix("features_")) for file in files]
        if max(years) >= research_end().year:  # by file name, so nothing is read
            raise HoldoutError(
                f"{data_dir / FOLDER} holds features from the locked holdout (holdout.start "
                f"{holdout_start()}, CLAUDE.md rule 5): rebuild with `qp features build`"
            )
        frame = pl.scan_parquet(files)
        found = frame.select(pl.col("version").unique()).collect()["version"].to_list()
        if found != [FEATURE_VERSION]:
            raise FeatureVersionError(
                f"features in {data_dir / FOLDER} are version {sorted(map(str, found))}, this code "
                f"needs {FEATURE_VERSION}: run `qp data actions` first, then `qp features build`"
            )
        if reason := stale_reason(data_dir):
            raise StaleFeaturesError(reason)
        return cls(frame)

    def newest_date(self) -> date | None:
        """The newest `date` in the whole table. For leakage checks, not for decisions."""
        newest = self._frame.select(pl.col("date").max()).collect().item()
        return newest if isinstance(newest, date) else None

    def subset(self, symbols: Collection[str], feature_names: Collection[str]) -> FeatureView:
        """The rows of `symbols` and `feature_names`, loaded into memory for repeated reading.
        One empty row per session of the whole table is kept, so `latest` still knows which
        session is the newest."""
        wanted = self._frame.filter(
            pl.col("symbol").is_in(list(symbols)),
            pl.col("feature_name").is_in(list(feature_names)),
        )
        markers = (
            self._frame.select("date", "as_of")
            .unique()
            .with_columns(
                pl.lit("").alias("symbol"),
                pl.lit("").alias("feature_name"),
                pl.lit(None, dtype=pl.Float64).alias("value"),
                pl.lit(FEATURE_VERSION).alias("version"),
            )
        )
        columns = ["symbol", "date", "feature_name", "value", "version", "as_of"]
        both = pl.concat([wanted.select(columns), markers.select(columns)])
        return FeatureView(both.collect(engine="streaming"))

    def replacing(self, rows: pl.DataFrame, feature_names: Collection[str]) -> FeatureView:
        """This view with every row of `feature_names` replaced by `rows` (perturbation only).
        Stays lazy: the stored table does not fit in memory."""
        kept = self._frame.filter(~pl.col("feature_name").is_in(list(feature_names)))
        return FeatureView(pl.concat([kept, rows.lazy().select(kept.collect_schema().names())]))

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
        max_age: timedelta | None = None,
    ) -> pl.DataFrame:
        """What is current at `asof`: the rows of the newest session known then, and no others.

        A feature that is absent on that session (the share did not trade, left EQ, or its window
        is null over a gap or a jump) is absent here: its value from before the gap or the jump is
        not a current one. The session is the newest `date` among ALL known rows, whatever
        `symbols` and `feature_names` ask for, so a share that stopped trading does not look
        current when it is asked for alone. It is the newest session of the TABLE: if the table was
        not rebuilt since, compare the returned `date` with the session you expect.

        `max_age` asks for older values on purpose: the newest row per symbol and feature whose
        `as_of` is at most that long (calendar time) before `asof`, each with its own `date`.
        """
        rows = self._known(asof, symbols, feature_names)
        if max_age is None:
            newest = self._known(asof, None, None).select(pl.col("date").max()).collect().item()
            rows = rows.filter(pl.col("date") == pl.lit(newest, dtype=pl.Date))
        else:
            if max_age < timedelta(0):
                raise ValueError(f"max_age must not be negative: {max_age}")
            oldest = _bound(asof) - max_age
            rows = rows.filter(pl.col("as_of") >= pl.lit(oldest, dtype=pl.Datetime("us", "UTC")))
        return (
            rows.sort("date")
            .group_by("symbol", "feature_name", maintain_order=True)
            .last()
            .select("symbol", "date", "feature_name", "value", "version", "as_of")
            .collect()
        )
