"""Point-in-time risk flags from the daily REG_IND files (P1-11).

One REG_IND file is one full snapshot of every security's surveillance state, published on day
D. A flag read from it is *known* on D (`as_of`) and usable from the next session (`valid_from`),
the same close-to-next-open rule as prices (ADR 0006). Each file replaces the one before, so a
flag absent from a later snapshot is cleared; that is why the snapshot dates and the full symbol
list of each snapshot are kept as well as the flagged rows: a symbol that is not in the snapshot
at all (new, renamed, delisted) is *unknown*, never clear (`UnknownSymbols`).

Values are the file's own: `100` means "not applicable" and is dropped; anything else (a GSM
stage, an ASM stage, `0`/`1` marks) is kept verbatim as text. `Status` other than `A` (the file
holds `S`) is a flag named `status`. Nothing here is guessed: a day with no file is "unknown",
never "clear" (`FlagsUnavailable`). Staleness: for a query day, the newest snapshot must have been
published on or after the NSE session before the last session on or before that day, i.e. at most
the one file for the previous session; a weekend or holiday gap is fine, a missed session is not.

Not sourced here, and not held as of 2026-12-22: price bands, pledge percentages, the results
(board meeting) calendar. See docs/tickets/P1-11.
"""

import json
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
# {file name: last date NSE answered "not published"}, written by `qp.data.reg_ind`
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
}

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
ACTIVE_STATUS: Final = "A"


class RiskFlagError(Exception):
    """A REG_IND file that cannot be read as one."""


class FlagsUnavailable(Exception):  # noqa: N818 - "unknown", not a fault of the caller
    """No usable snapshot for the date asked: the flags are unknown, not clear."""


class UnknownSymbols(FlagsUnavailable):
    """Symbols asked about that are not in the snapshot in force: unknown, not clear."""

    def __init__(self, symbols: set[str], asof: date) -> None:
        super().__init__(f"not in the REG_IND snapshot in force on {asof}: {sorted(symbols)}")
        self.symbols = symbols


@dataclass(frozen=True)
class Snapshot:
    as_of: date
    valid_from: date
    source: str
    rows: pl.DataFrame
    symbols: frozenset[str]


@dataclass(frozen=True)
class RiskFlags:
    rows: pl.DataFrame  # flagged rows only: ROW_SCHEMA
    snapshots: pl.DataFrame  # every snapshot read, flagged or not: SNAPSHOT_SCHEMA


def _slug(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")


def read_misses(data_dir: Path) -> dict[str, date]:
    """When each REG_IND file was last found not published yet."""
    path = data_dir / REG_IND_DIR / MISSES
    if not path.exists():
        return {}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return {name: date.fromisoformat(day) for name, day in record.items()}
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise RiskFlagError(f"{path} is unreadable: {error}") from error


def parse_reg_ind(
    path: Path,
    *,
    next_session: Callable[[date], date],
    missing_on: date | None = None,
) -> Snapshot:
    """The flagged rows of one REG_IND file. `next_session(D)` is the first session after D.

    `missing_on` is the last date the file was seen to be unpublished: if that is after D, the
    flags are usable only from the session after it, never from the earlier date."""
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
    valid_from = next_session(max(day, missing_on or day))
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
    if "status" in by_lower:
        parts.append(
            frame.select(
                pl.col(symbol).str.strip_chars().alias("symbol"),
                pl.lit("status").alias("flag"),
                pl.col(by_lower["status"]).str.strip_chars().fill_null("unknown").alias("value"),
            ).filter(pl.col("value") != ACTIVE_STATUS)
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
    symbols = frozenset(frame[symbol].str.strip_chars().drop_nulls().to_list())
    return Snapshot(as_of=day, valid_from=valid_from, source=path.name, rows=rows, symbols=symbols)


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
            },
            schema=SNAPSHOT_SCHEMA,  # type: ignore[arg-type]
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
    Only flagged rows are returned: a symbol missing here is clear *only if* it is in the
    snapshot's symbol list; use `flagged_symbols`, which checks that.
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
    """Those of `universe` carrying any of the named flags on `asof`.

    Raises `UnknownSymbols` (a `FlagsUnavailable`) if any symbol of `universe` is not in the
    snapshot in force: unknown is never treated as clear.
    """
    newest = _newest(flags, asof, next_session=next_session, previous_session=previous_session)
    known = set(newest["symbols"][0].to_list())
    wanted = set(universe)
    if wanted - known:
        raise UnknownSymbols(wanted - known, asof)
    frame = flags.rows.filter(
        (pl.col("as_of") == newest["as_of"][0]) & pl.col("flag").is_in(sorted(names))
    )
    return set(frame["symbol"].to_list()) & wanted
