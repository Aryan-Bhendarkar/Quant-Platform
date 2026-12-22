"""Point-in-time risk flags from the daily REG_IND files (P1-11).

The risk engine's entry point is `flagged_symbols`. `flags_at` only lists flagged rows, for
reporting: a symbol absent from it is not proof of clear.

One REG_IND file is one full snapshot of every security's surveillance state, published on day
D. A flag read from it is *known* on D (`as_of`) and usable from the next session (`valid_from`),
the same close-to-next-open rule as prices (ADR 0006). Each file replaces the one before, so a
flag absent from a later snapshot is cleared; that is why the snapshot dates and the full symbol
list of each snapshot are kept as well as the flagged rows: a symbol that is not in the snapshot
at all (new, renamed, delisted) is *unknown*, never clear (`UnknownSymbols`).

Values are the file's own: `100` means "not applicable" and is dropped; anything else (a GSM
stage, an ASM stage, `0`/`1` marks) is kept verbatim as text. `Status` other than `A` (the file
holds `S`) is a flag named `status`. Nothing here is guessed: a day with no file is "unknown",
never "clear" (`FlagsUnavailable`).

Reading fails closed. Every `REQUIRED` column must be there (a renamed one is an error), a
duplicate header or a value in a "filler" column is an error, and a blank cell is the value
"unknown", which counts as flagged. Each snapshot records which flag names it carried; asking for
any other name raises `UnknownFlags`. Staleness: for a query day, the newest snapshot must have been
published on or after the NSE session before the last session on or before that day, i.e. at most
the one file for the previous session; a weekend or holiday gap is fine, a missed session is not.

Not sourced here, and not held as of 2026-12-22: price bands, pledge percentages, the results
(board meeting) calendar. See docs/tickets/P1-11.
"""

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final

import polars as pl

NOT_APPLICABLE: Final = "100"
REG_IND_DIR: Final = Path("raw") / "surveillance" / "reg_ind"
ROWS_FILE: Final = Path("reference") / "risk_flags.parquet"
SNAPSHOTS_FILE: Final = Path("reference") / "risk_flag_snapshots.parquet"
NAME: Final = re.compile(r"^REG_IND(\d{6})\.csv$", re.I)
NORMAL_SERIES: Final = "EQ"
# {file name: last date we had no usable file, or the day a late one was fetched}, written by
# `qp.data.nse_files`
MISSES: Final = "not_published.json"

ROW_SCHEMA: Final = {
    "symbol": pl.Utf8,
    "flag": pl.Utf8,
    "value": pl.Utf8,
    "valid_from": pl.Date,
    "as_of": pl.Date,
    "source": pl.Utf8,
}
SNAPSHOT_SCHEMA: Final = {
    "as_of": pl.Date,
    "valid_from": pl.Date,
    "source": pl.Utf8,
    "symbols": pl.List(pl.Utf8),  # every symbol in the file, flagged or not
    "flags": pl.List(pl.Utf8),  # every flag name the file carried, raised or not
    "digest": pl.Utf8,  # of this snapshot's flagged rows, to reject files from two builds
}

# REG_IND column (lower case) -> flag name. All are required. Other columns get a slug.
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
REQUIRED: Final = ("symbol", "series", "status", *FLAG_NAMES)
IGNORED: Final = {"scripcode", "nse_exclusive"}  # identity, not flags
ACTIVE_STATUS: Final = "A"
UNKNOWN: Final = "unknown"  # the value of a blank cell


class RiskFlagError(Exception):
    """A REG_IND file that cannot be read as one."""


class FlagsUnavailable(Exception):  # noqa: N818 - "unknown", not a fault of the caller
    """No usable snapshot for the date asked: the flags are unknown, not clear."""


class UnknownSymbols(FlagsUnavailable):
    """Symbols asked about that are not in the snapshot in force: unknown, not clear."""

    def __init__(self, symbols: set[str], asof: date) -> None:
        super().__init__(f"not in the REG_IND snapshot in force on {asof}: {sorted(symbols)}")
        self.symbols = symbols


class UnknownFlags(FlagsUnavailable):
    """Flag names asked about that the snapshot in force did not carry: unknown, not clear."""

    def __init__(self, names: set[str], asof: date) -> None:
        super().__init__(
            f"flag name(s) not carried by the REG_IND snapshot in force on {asof}: {sorted(names)}"
        )
        self.names = names


@dataclass(frozen=True)
class Snapshot:
    as_of: date
    valid_from: date
    source: str
    rows: pl.DataFrame
    symbols: frozenset[str]
    flags: frozenset[str]


@dataclass(frozen=True)
class RiskFlags:
    rows: pl.DataFrame  # flagged rows only: ROW_SCHEMA
    snapshots: pl.DataFrame  # every snapshot read, flagged or not: SNAPSHOT_SCHEMA


def _slug(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")


def read_misses(data_dir: Path) -> dict[str, date]:
    """For each REG_IND file that was ever missing or damaged: the last day it was, or was fetched
    late."""
    path = data_dir / REG_IND_DIR / MISSES
    if not path.exists():
        return {}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return {name: date.fromisoformat(day) for name, day in record.items()}
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise RiskFlagError(f"{path} is unreadable: {error}") from error


def read_cells(path: Path) -> pl.DataFrame:
    """The cells of one file, stripped, blank as null, columns named by flag (or identity) name.

    "filler" columns are dropped once shown to be empty. Raises `RiskFlagError` for any content
    that cannot be read as REG_IND; the file's name is not looked at (a download in progress is
    checked with this before it is stored).
    """
    try:
        raw = pl.read_csv(path, has_header=False, infer_schema_length=0, encoding="utf8-lossy")
    except pl.exceptions.PolarsError as error:
        raise RiskFlagError(f"{path.name}: not a readable CSV: {error}") from error
    headers = [(cell or "").lstrip("\ufeff").strip() for cell in raw.row(0)]
    cells = raw.slice(1).select(
        pl.when(pl.col(column).str.strip_chars() != "")
        .then(pl.col(column).str.strip_chars())
        .alias(column)
        for column in raw.columns
    )
    present = {header.lower() for header in headers}
    missing = [column for column in REQUIRED if column not in present]
    if missing:
        raise RiskFlagError(f"{path.name}: missing column(s): {missing}")
    keep: dict[str, str] = {}  # name -> column in `cells`
    for header, column in zip(headers, cells.columns, strict=True):
        lower = header.lower()
        if not lower or lower.startswith("filler"):
            if cells[column].count():
                raise RiskFlagError(f"{path.name}: column {header!r} should be empty but is not")
            continue
        name = FLAG_NAMES.get(lower) or _slug(lower)
        if name in keep:
            raise RiskFlagError(f"{path.name}: duplicate column {header!r} ({name})")
        keep[name] = column
    frame = cells.select(pl.col(column).alias(name) for name, column in keep.items())
    if frame["symbol"].null_count():
        raise RiskFlagError(f"{path.name}: a row has no Symbol")
    return frame


def parse_reg_ind(
    path: Path,
    *,
    next_session: Callable[[date], date],
    missing_on: date | None = None,
) -> Snapshot:
    """The flagged rows of one REG_IND file. `next_session(D)` is the first session after D.

    `missing_on` is the last date no usable file was held (or a late one was first fetched):
    if that is after D, the
    flags are usable only from the session after it, never from the earlier date."""
    match = NAME.match(path.name)
    if match is None:
        raise RiskFlagError(f"not a REG_IND<ddmmyy>.csv file name: {path.name}")
    try:
        day = datetime.strptime(match[1], "%d%m%y").date()  # noqa: DTZ007
    except ValueError as error:
        raise RiskFlagError(f"{path.name}: the date in the name is not a date") from error
    frame = read_cells(path)
    valid_from = next_session(max(day, missing_on or day))
    # column -> the value that means "nothing to flag"
    normal = {"status": ACTIVE_STATUS, "series": NORMAL_SERIES}
    names = [name for name in frame.columns if name != "symbol" and name not in IGNORED]
    parts = [
        frame.select(
            "symbol",
            pl.lit(name).alias("flag"),
            pl.col(name).fill_null(UNKNOWN).alias("value"),
        ).filter(pl.col("value") != normal.get(name, NOT_APPLICABLE))
        for name in names
    ]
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
    return Snapshot(
        as_of=day,
        valid_from=valid_from,
        source=path.name,
        rows=rows,
        symbols=frozenset(frame["symbol"].to_list()),
        flags=frozenset(names),
    )


def _digest(rows: pl.DataFrame) -> str:
    """A fingerprint of one snapshot's flagged rows, independent of their order."""
    ordered = sorted(rows.select(list(ROW_SCHEMA)).rows())
    return hashlib.sha256(repr(ordered).encode("utf-8")).hexdigest()


def build(data_dir: Path, *, next_session: Callable[[date], date]) -> RiskFlags:
    """Every REG_IND file held under `raw/surveillance/reg_ind`."""
    folder = data_dir / REG_IND_DIR
    files = sorted(p for p in folder.glob("*.csv") if NAME.match(p.name)) if folder.is_dir() else []
    if not files:
        raise FlagsUnavailable(f"no REG_IND files under {folder}")
    misses = read_misses(data_dir)
    snaps = sorted(
        (parse_reg_ind(p, next_session=next_session, missing_on=misses.get(p.name)) for p in files),
        key=lambda s: s.as_of,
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
                "symbols": [sorted(s.symbols) for s in snaps],
                "flags": [sorted(s.flags) for s in snaps],
                "digest": [_digest(s.rows) for s in snaps],
            },
            schema=SNAPSHOT_SCHEMA,  # type: ignore[arg-type]
        ),
    )


def _write(frame: pl.DataFrame, target: Path) -> None:
    temporary = target.with_name(target.name + ".tmp")
    frame.write_parquet(temporary)
    os.replace(temporary, target)  # atomic: a crash leaves the old file intact


def save(flags: RiskFlags, data_dir: Path) -> None:
    """Rows first, snapshots last; `load` rejects a pair left over from an interrupted save."""
    (data_dir / ROWS_FILE).parent.mkdir(parents=True, exist_ok=True)
    _write(flags.rows, data_dir / ROWS_FILE)
    _write(flags.snapshots, data_dir / SNAPSHOTS_FILE)


def load(data_dir: Path) -> RiskFlags:
    """The saved flags, or `FlagsUnavailable` if absent, unreadable or not from one build."""
    rebuild = "run `qp data flags`"
    try:
        rows = pl.read_parquet(data_dir / ROWS_FILE)
        snapshots = pl.read_parquet(data_dir / SNAPSHOTS_FILE)
    except FileNotFoundError as error:
        raise FlagsUnavailable(f"risk flags not built: {rebuild}") from error
    except (OSError, pl.exceptions.PolarsError) as error:
        raise FlagsUnavailable(f"risk flags unreadable ({error}): {rebuild}") from error
    if dict(rows.schema) != ROW_SCHEMA or dict(snapshots.schema) != SNAPSHOT_SCHEMA:
        raise FlagsUnavailable(f"risk flags are in an old or wrong format: {rebuild}")
    dates = snapshots["as_of"].to_list()
    matches = set(rows["as_of"].to_list()) <= set(dates) and all(
        _digest(rows.filter(pl.col("as_of") == as_of)) == digest
        for as_of, digest in zip(dates, snapshots["digest"].to_list(), strict=True)
    )
    if not matches:
        raise FlagsUnavailable(f"risk flag rows and snapshots are from different builds: {rebuild}")
    return RiskFlags(rows=rows, snapshots=snapshots)


def _newest(
    flags: RiskFlags,
    asof: date,
    *,
    next_session: Callable[[date], date],
    previous_session: Callable[[date], date],
) -> pl.DataFrame:
    """The newest snapshot row usable on `asof`, if it is fresh enough; else `FlagsUnavailable`."""
    usable = flags.snapshots.filter(pl.col("valid_from") <= asof)
    if usable.is_empty():
        raise FlagsUnavailable(f"no REG_IND snapshot usable on {asof}")
    newest = usable.sort("as_of").tail(1)
    published = newest["as_of"][0]
    last_session = previous_session(next_session(asof))  # last session on or before asof
    needed = previous_session(last_session)  # the file published on the session before it
    if published < needed:
        raise FlagsUnavailable(
            f"newest REG_IND snapshot ({published}) is older than the previous session "
            f"({needed}) for {asof}"
        )
    return newest


def flags_at(
    flags: RiskFlags,
    asof: date,
    *,
    next_session: Callable[[date], date],
    previous_session: Callable[[date], date],
) -> pl.DataFrame:
    """Flagged rows in force on `asof`: the latest snapshot usable by then (valid_from <= asof).

    A snapshot published on D is invisible on D and earlier. Raises `FlagsUnavailable` if there is
    none, or if it was published before the session preceding the last session on or before
    `asof` (staleness is measured from `as_of`, using the NSE calendar's two callables).
    For reporting only. Only flagged rows are returned, so a symbol absent from the result is not
    proof that it is clear: it may be missing from the snapshot altogether. Decisions use
    `flagged_symbols`, which checks that.
    """
    newest = _newest(flags, asof, next_session=next_session, previous_session=previous_session)
    return flags.rows.filter(pl.col("as_of") == newest["as_of"][0])


def flagged_symbols(
    flags: RiskFlags,
    asof: date,
    names: set[str],
    *,
    universe: Iterable[str],
    next_session: Callable[[date], date],
    previous_session: Callable[[date], date],
) -> set[str]:
    """Those of `universe` carrying any of the named flags on `asof`: the risk engine's entry point.

    `asof` is the trade date: the session at whose open the orders would fill. It is not the day
    the decision is made (the session before). Only files usable by then are read, that is
    published, and for a late file fetched, on a session before `asof`.
    `names` are flag names (`FLAG_NAMES` values, "status", "series", or the slug of a newer
    column), not REG_IND headers. A blank cell counts as flagged. Raises `FlagsUnavailable` when
    the answer is unknown, never treating it as clear: no fresh snapshot; `UnknownFlags` for no
    names or a name the snapshot in force did not carry; `UnknownSymbols` for a symbol of
    `universe` that is not in it.
    """
    newest = _newest(flags, asof, next_session=next_session, previous_session=previous_session)
    unknown_names = names - set(newest["flags"][0].to_list())
    if unknown_names or not names:
        raise UnknownFlags(unknown_names, asof)
    known = set(newest["symbols"][0].to_list())
    wanted = set(universe)
    if wanted - known:
        raise UnknownSymbols(wanted - known, asof)
    frame = flags.rows.filter(
        (pl.col("as_of") == newest["as_of"][0]) & pl.col("flag").is_in(sorted(names))
    )
    return set(frame["symbol"].to_list()) & wanted
