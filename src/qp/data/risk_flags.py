"""Point-in-time risk flags from the daily REG_IND files (P1-11).

One REG_IND file is one full snapshot of every security's surveillance state, published on day
D. A flag read from it is *known* on D (`as_of`) and usable from the next session (`valid_from`),
the same close-to-next-open rule as prices (ADR 0006). Each file replaces the one before, so a
flag absent from a later snapshot is cleared; that is why the snapshot dates are kept as well as
the flagged rows.

Values are the file's own: `100` means "not applicable" and is dropped; anything else (a GSM
stage, an ASM stage, `0`/`1` marks) is kept verbatim as text. Nothing here is guessed: a day with
no file is "unknown", never "clear" (`FlagsUnavailable`).

Not sourced here, and not held as of 2026-12-22: price bands, pledge percentages, the results
(board meeting) calendar. See docs/tickets/P1-11.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import polars as pl

NOT_APPLICABLE: Final = "100"
REG_IND_DIR: Final = Path("raw") / "surveillance" / "reg_ind"
ROWS_FILE: Final = Path("reference") / "risk_flags.parquet"
SNAPSHOTS_FILE: Final = Path("reference") / "risk_flag_snapshots.parquet"
NAME: Final = re.compile(r"^REG_IND(\d{6})\.csv$", re.I)
NORMAL_SERIES: Final = "EQ"
MAX_AGE_DAYS: Final = 7  # a snapshot older than this (calendar days) is not trusted as "today"

ROW_SCHEMA: Final = {
    "symbol": pl.Utf8,
    "flag": pl.Utf8,
    "value": pl.Utf8,
    "valid_from": pl.Date,
    "as_of": pl.Date,
    "source": pl.Utf8,
}
SNAPSHOT_SCHEMA: Final = {"as_of": pl.Date, "valid_from": pl.Date, "source": pl.Utf8}

# REG_IND column (lower case) -> flag name. Columns not listed and not "filler*" get a slug.
FLAG_NAMES: Final = {
    "gsm": "gsm_stage",
    "long_term_additional_surveillance_measure (long term asm)": "asm_long_term",
    "short_term_additional_surveillance_measure (short term asm)": "asm_short_term",
    "esm": "esm",
    "insolvency_resolution_process(irp)": "irp",
    "pledge": "pledge",
    "total pledge": "total_pledge",
    "the overall encumbered share in the scrip is more than 50 percent.": "encumbrance_gt_50pct",
    "loss making": "loss_making",
    "under bz/sz series": "bz_sz_series",
    "default": "default",
    "ica": "ica",
    "unsolicited_sms": "unsolicited_sms",
    "add-on_pb": "add_on_pb",
    "social media platforms": "social_media",
    "company has failed to pay annual listing fee": "listing_fee_unpaid",
    "derivative contracts in the scrip to be moved out of f and o": "out_of_fo",
}
IDENTITY: Final = {"scripcode", "symbol", "nse exclusive", "status", "series"}


class RiskFlagError(Exception):
    """A REG_IND file that cannot be read as one."""


class FlagsUnavailable(Exception):  # noqa: N818 - "unknown", not a fault of the caller
    """No usable snapshot for the date asked: the flags are unknown, not clear."""


@dataclass(frozen=True)
class Snapshot:
    as_of: date
    valid_from: date
    source: str
    rows: pl.DataFrame


@dataclass(frozen=True)
class RiskFlags:
    rows: pl.DataFrame  # flagged rows only: ROW_SCHEMA
    snapshots: pl.DataFrame  # every snapshot read, flagged or not: SNAPSHOT_SCHEMA


def _slug(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")


def parse_reg_ind(path: Path, *, next_session: Callable[[date], date]) -> Snapshot:
    """The flagged rows of one REG_IND file. `next_session(D)` is the first session after D."""
    match = NAME.match(path.name)
    if match is None:
        raise RiskFlagError(f"not a REG_IND<ddmmyy>.csv file name: {path.name}")
    try:
        day = datetime.strptime(match[1], "%d%m%y").date()  # noqa: DTZ007
    except ValueError as error:
        raise RiskFlagError(f"{path.name}: the date in the name is not a date") from error
    frame = pl.read_csv(path, infer_schema_length=0, encoding="utf8-lossy")
    by_lower = {name.strip().lower(): name for name in frame.columns}
    if not {"symbol", "series", "gsm"} <= by_lower.keys():
        raise RiskFlagError(f"{path.name}: needs Symbol, Series and GSM columns")
    valid_from = next_session(day)
    symbol, series = by_lower["symbol"], by_lower["series"]
    parts: list[pl.DataFrame] = []
    for lower, column in by_lower.items():
        if lower in IDENTITY or lower.startswith("filler"):
            continue
        parts.append(
            frame.select(
                pl.col(symbol).str.strip_chars().alias("symbol"),
                pl.lit(FLAG_NAMES.get(lower, _slug(lower))).alias("flag"),
                pl.col(column).str.strip_chars().alias("value"),
            ).filter(pl.col("value").is_not_null() & (pl.col("value") != NOT_APPLICABLE))
        )
    parts.append(
        frame.select(
            pl.col(symbol).str.strip_chars().alias("symbol"),
            pl.lit("series").alias("flag"),
            pl.col(series).str.strip_chars().alias("value"),
        ).filter(pl.col("value").is_not_null() & (pl.col("value") != NORMAL_SERIES))
    )
    rows = (
        pl.concat(parts)
        .with_columns(
            pl.lit(valid_from).alias("valid_from"),
            pl.lit(day).alias("as_of"),
            pl.lit(path.name).alias("source"),
        )
        .select(list(ROW_SCHEMA))
        .cast(ROW_SCHEMA)  # type: ignore[arg-type]
        .sort(["symbol", "flag"])
    )
    return Snapshot(as_of=day, valid_from=valid_from, source=path.name, rows=rows)


def build(data_dir: Path, *, next_session: Callable[[date], date]) -> RiskFlags:
    """Every REG_IND file held under `raw/surveillance/reg_ind`."""
    folder = data_dir / REG_IND_DIR
    files = sorted(p for p in folder.glob("*.csv") if NAME.match(p.name)) if folder.is_dir() else []
    if not files:
        raise FlagsUnavailable(f"no REG_IND files under {folder}")
    snaps = sorted(
        (parse_reg_ind(p, next_session=next_session) for p in files), key=lambda s: s.as_of
    )
    if len({s.as_of for s in snaps}) != len(snaps):
        raise RiskFlagError("two REG_IND files for the same day")
    return RiskFlags(
        rows=pl.concat([s.rows for s in snaps]),
        snapshots=pl.DataFrame(
            {
                "as_of": [s.as_of for s in snaps],
                "valid_from": [s.valid_from for s in snaps],
                "source": [s.source for s in snaps],
            },
            schema=SNAPSHOT_SCHEMA,
        ),
    )


def save(flags: RiskFlags, data_dir: Path) -> None:
    (data_dir / ROWS_FILE).parent.mkdir(parents=True, exist_ok=True)
    flags.rows.write_parquet(data_dir / ROWS_FILE)
    flags.snapshots.write_parquet(data_dir / SNAPSHOTS_FILE)


def load(data_dir: Path) -> RiskFlags:
    try:
        return RiskFlags(
            rows=pl.read_parquet(data_dir / ROWS_FILE),
            snapshots=pl.read_parquet(data_dir / SNAPSHOTS_FILE),
        )
    except FileNotFoundError as error:
        raise FlagsUnavailable("risk flags not built: run `qp data flags`") from error


def flags_at(flags: RiskFlags, asof: date, *, max_age_days: int = MAX_AGE_DAYS) -> pl.DataFrame:
    """Flags in force on `asof`: the latest snapshot usable by then (valid_from <= asof).

    A snapshot published on D is invisible on D and earlier. Raises `FlagsUnavailable` if there is
    none, or the newest is more than `max_age_days` calendar days old: unknown is not clear.
    """
    usable = flags.snapshots.filter(pl.col("valid_from") <= asof)
    if usable.is_empty():
        raise FlagsUnavailable(f"no REG_IND snapshot usable on {asof}")
    newest = usable["as_of"].max()
    if not isinstance(newest, date):
        raise FlagsUnavailable(f"no REG_IND snapshot usable on {asof}")
    if asof - newest > timedelta(days=max_age_days):
        raise FlagsUnavailable(f"newest REG_IND snapshot ({newest}) is too old for {asof}")
    return flags.rows.filter(pl.col("as_of") == newest)


def flagged_symbols(
    flags: RiskFlags, asof: date, names: set[str], *, max_age_days: int = MAX_AGE_DAYS
) -> set[str]:
    """Symbols carrying any of the named flags on `asof`."""
    frame = flags_at(flags, asof, max_age_days=max_age_days)
    return set(frame.filter(pl.col("flag").is_in(sorted(names)))["symbol"].to_list())
