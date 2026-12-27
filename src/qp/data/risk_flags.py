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
"unknown", which counts as flagged. A file with a header and no rows is an error. Each snapshot
records which flag names it carried; asking for any other name raises `UnknownFlags`. A date the
NSE calendar cannot answer for is `FlagsUnavailable`. Staleness: for a query day, the newest
snapshot must have been published on or after the NSE session before the last session on or before
that day, i.e. at most the one file for the previous session; a weekend or holiday gap is fine, a
missed session is not.

When we had each file (`FIRST_HELD`, kept by `qp.data.nse_files.note_first_held` and the nightly
download). A file is usable from the session after the later of D and the day we first had it:

- downloaded by this program, by any command: the day of the download;
- saved by a person, for a day from before the nightly download began: D itself. This is history
  the owner fills in by hand; NSE published it on D, so it keeps its own date;
- saved by a person, for a later day, or for a day we already hold a file for (a revision): the
  day a run or `qp data flags` first saw it, because until then we did not have it.

A held file overwritten in place (its SHA-256 changed) is dated like a revision, and what the old
content said is lost: save the new one beside it instead.

Revisions. One day may have several files, with the names a browser or `qp.data.inbox` gives them
(`NAME`): `REG_IND211226.csv`, `REG_IND211226 (1).csv`, `REG_IND211226-<sha8>.csv`. Nothing in them
says which is right, so every version in hand by the query day counts: a symbol flagged in any of
them is flagged, until the next day's file replaces them all. A symbol flagged in none of them is
clear only if every one of them lists it, else it is unknown: one of them may be cut off. A flag
name must be in every one of them. A file with fewer than `MIN_SECURITIES` symbols, any other
file named like REG_IND, or any other `.csv` in the folder, is an error, never skipped.

A file known to be bad. When the flags cannot be rebuilt, the tables saved before it are older than
what we hold, so they must not read as clear: the time of the failure is kept (`BAD_WINDOWS`) until
a build succeeds. A trade date whose open (09:15 IST) falls after the failure was seen is unknown
(`FlagsUnavailable`), unless the build succeeded on a day before it (like a file, a fix counts from
the session after it). Nothing already known at an earlier open changes, and a later fix does not
make those trade dates known again. A file nobody has tried to read yet is not "known".

Recovering an unreadable `BAD_WINDOWS` file (nothing reads as clear until then): restore it from a
backup. Without one, do not just delete it, which forgets the unknown days; replace its content with
one window that starts before the damage, then run `qp data flags`:
`[{"since": "2026-12-01T00:00:00+05:30", "until": null, "error": "record lost"}]`
Every trade date from `since` to the day of that run stays unknown.

Not sourced here, and not held as of 2026-12-22: price bands, pledge percentages, the results
(board meeting) calendar. See docs/tickets/P1-11.
"""

import hashlib
import json
import logging
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Final

import polars as pl

log = logging.getLogger("qp.daily")

NOT_APPLICABLE: Final = "100"
REG_IND_DIR: Final = Path("raw") / "surveillance" / "reg_ind"
ROWS_FILE: Final = Path("reference") / "risk_flags.parquet"
SNAPSHOTS_FILE: Final = Path("reference") / "risk_flag_snapshots.parquet"
# a browser adds " (1)" to a name already taken, `qp.data.inbox` adds "-<sha8>"
NAME: Final = re.compile(r"^REG_IND(\d{6})(?: \(\d+\))?(?:-[0-9a-f]{8})?\.csv$", re.I)
LOOKS_LIKE: Final = re.compile(r"reg[\W_]*ind", re.I)  # REG_IND however it was retyped
UNFINISHED: Final = (".part", ".tmp")  # a copy still being written, or left by a crash
NORMAL_SERIES: Final = "EQ"
MIN_SECURITIES: Final = 3000  # a file lists every NSE security, about 3,600: fewer is cut off
# {file name: last date NSE had no usable file for us}, written by `qp.data.nse_files`
MISSES: Final = "not_published.json"
# {"nightly_since": the first session the nightly download asked for, or null,
#  "files": {file name: {"day": the day we first had it, or null for history dated by its name,
#                        "sha256": of the content that day is for}}}
FIRST_HELD: Final = "first_held.json"
# [{"since": when a build first failed, "until": when one next succeeded or null, "error": why}]
BAD_WINDOWS: Final = "bad_windows.json"
IST: Final = timezone(timedelta(hours=5, minutes=30))  # qp.data.calendar.IST, not importable here
SESSION_OPEN: Final = time(9, 15)  # IST: what was known before this counts for that trade date
ERROR_LENGTH: Final = 300
UNPROTECTED: Final = "DO NOT TRUST THE SAVED RISK FLAGS: not marked unknown and not removed"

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
class BadWindow:
    since: datetime  # the flags could not be rebuilt
    until: datetime | None  # and then could, or not yet
    error: str


@dataclass(frozen=True)
class RiskFlags:
    rows: pl.DataFrame  # flagged rows only: ROW_SCHEMA
    snapshots: pl.DataFrame  # every snapshot read, flagged or not: SNAPSHOT_SCHEMA
    bad_windows: tuple[BadWindow, ...] = ()


def _slug(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")


def read_misses(data_dir: Path) -> dict[str, date]:
    """For each REG_IND file that was ever missing or damaged: the last day it was."""
    path = data_dir / REG_IND_DIR / MISSES
    if not path.exists():
        return {}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return {name: date.fromisoformat(day) for name, day in record.items()}
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise RiskFlagError(f"{path} is unreadable: {error}") from error


@dataclass(frozen=True)
class Arrival:
    day: date | None  # None: history, dated by its name
    sha256: str


@dataclass
class FirstHeld:
    nightly_since: date | None = None
    files: dict[str, Arrival] = field(default_factory=dict)


def read_first_held(data_dir: Path) -> FirstHeld:
    path = data_dir / REG_IND_DIR / FIRST_HELD
    if not path.exists():
        return FirstHeld()

    def day(text: str | None) -> date | None:
        return None if text is None else date.fromisoformat(text)

    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        files = {
            name: Arrival(day(entry["day"]), str(entry["sha256"]))
            for name, entry in record["files"].items()
        }
        return FirstHeld(day(record["nightly_since"]), files)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        raise RiskFlagError(
            f"{path} is unreadable ({error}). Restore it from a backup; do not delete it: files "
            "that arrived late would be backdated to the day in their names"
        ) from error


def write_first_held(data_dir: Path, record: FirstHeld) -> None:
    def text(day: date | None) -> str | None:
        return day.isoformat() if day else None

    body = {
        "nightly_since": text(record.nightly_since),
        "files": {
            name: {"day": text(arrival.day), "sha256": arrival.sha256}
            for name, arrival in sorted(record.files.items())
        },
    }
    write_json(data_dir / REG_IND_DIR / FIRST_HELD, body)


def write_json(target: Path, body: object) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(json.dumps(body, indent=1), encoding="utf-8")
    os.replace(partial, target)


def read_bad_windows(data_dir: Path) -> tuple[BadWindow, ...]:
    path = data_dir / REG_IND_DIR / BAD_WINDOWS
    if not path.exists():
        return ()

    def moment(text: str) -> datetime:
        value = datetime.fromisoformat(text)
        if value.tzinfo is None:
            raise ValueError(f"no timezone: {text}")
        return value

    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):  # {} or "" would read as "no file was ever bad"
            raise TypeError("not a list of windows")
        return tuple(
            BadWindow(
                moment(entry["since"]),
                None if entry["until"] is None else moment(entry["until"]),
                str(entry["error"]),
            )
            for entry in entries
        )
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        raise RiskFlagError(
            f"{path} is unreadable ({error}). Restore it from a backup; deleting it forgets which "
            "days the flags were unknown (recovery: see qp.data.risk_flags)"
        ) from error


def _write_bad_windows(data_dir: Path, windows: Iterable[BadWindow]) -> None:
    body = [
        {
            "since": window.since.isoformat(),
            "until": window.until.isoformat() if window.until else None,
            "error": window.error,
        }
        for window in windows
    ]
    write_json(data_dir / REG_IND_DIR / BAD_WINDOWS, body)


def note_build_failed(data_dir: Path, now: datetime, error: str) -> str:
    """Keep that from `now` the saved flags are behind a file we hold. Never raises: if that cannot
    be recorded, the saved flags are removed, which also leaves them unknown. Returns
    `UNPROTECTED` if neither could be done, so that the caller says so, else ""."""
    try:
        windows = read_bad_windows(data_dir)
        if all(window.until is not None for window in windows):  # the first sighting is kept
            _write_bad_windows(data_dir, [*windows, BadWindow(now, None, error[:ERROR_LENGTH])])
    except (RiskFlagError, OSError) as fault:
        log.warning("bad REG_IND window not recorded, saved flags removed: %s", fault)
        try:
            (data_dir / SNAPSHOTS_FILE).unlink(missing_ok=True)
        except OSError as stuck:
            log.error("%s: %s", UNPROTECTED, stuck)
            return UNPROTECTED
    return ""


def note_build_ok(data_dir: Path, now: datetime) -> None:
    windows = read_bad_windows(data_dir)
    if any(window.until is None for window in windows):
        _write_bad_windows(
            data_dir, [w if w.until is not None else replace(w, until=now) for w in windows]
        )


def file_day(name: str) -> date:
    match = NAME.match(name)
    if match is None:
        raise RiskFlagError(f"not a REG_IND<ddmmyy>.csv file name: {name}")
    try:
        return datetime.strptime(match[1], "%d%m%y").date()  # noqa: DTZ007
    except ValueError as error:
        raise RiskFlagError(f"{name}: the date in the name is not a date") from error


def held_files(data_dir: Path) -> list[Path]:
    """Every REG_IND file held, by day, the plain name first. A `.csv`, or a name that looks like
    REG_IND, that is not recognised raises: it may be a correction (mistyped), and skipping it
    could read as clear."""
    folder = data_dir / REG_IND_DIR
    files = []
    for path in folder.iterdir() if folder.is_dir() else []:
        name = path.name.lower()
        ours = name.endswith(".csv") or LOOKS_LIKE.search(name)
        if not ours or name.endswith(UNFINISHED):
            continue
        if not NAME.match(path.name):
            raise RiskFlagError(
                f"{path}: file name not recognised. Rename it to REG_IND<ddmmyy>.csv (add ' (1)' "
                "if that name is taken) or move it out of the folder"
            )
        files.append(path)
    return sorted(files, key=lambda path: (file_day(path.name), len(path.name), path.name))


def _session(find: Callable[[date], date], day: date) -> date:
    """A session from the caller's calendar. Whatever stops it answering (`CalendarError` for a
    year with no holiday list) leaves the flags unknown, so callers have one error to handle."""
    try:
        return find(day)
    except Exception as error:
        raise FlagsUnavailable(f"the NSE calendar cannot answer for {day}: {error}") from error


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
    if frame.is_empty():
        raise RiskFlagError(f"{path.name}: no securities below the header")
    if frame["symbol"].null_count():
        raise RiskFlagError(f"{path.name}: a row has no Symbol")
    return frame


def check_count(name: str, symbols: Iterable[str]) -> None:
    """Raise if there are too few symbols for a whole file, downloaded or saved by hand."""
    if (count := len(set(symbols))) < MIN_SECURITIES:
        raise RiskFlagError(f"{name}: only {count} securities (cut off?)")


def parse_reg_ind(
    path: Path,
    *,
    next_session: Callable[[date], date],
    had_on: date | None = None,
) -> Snapshot:
    """The flagged rows of one REG_IND file. `next_session(D)` is the first session after D.

    `had_on` is the day we first had the file: if that is after D, the flags are usable only from
    the session after it."""
    day = file_day(path.name)
    frame = read_cells(path)
    valid_from = _session(next_session, max(day, had_on or day))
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
    """Every REG_IND file held under `raw/surveillance/reg_ind`: one snapshot per file, so a day
    with a revision has two. Call `nse_files.note_first_held` first."""
    files = held_files(data_dir)
    if not files:
        raise FlagsUnavailable(f"no REG_IND files under {data_dir / REG_IND_DIR}")
    misses, first_held = read_misses(data_dir), read_first_held(data_dir).files
    versions = Counter(file_day(path.name) for path in files)
    snaps = []
    for path in files:
        if versions[file_day(path.name)] > 1 and path.name not in first_held:
            raise RiskFlagError(
                f"two REG_IND files for the same day, and no record of when {path.name} arrived: "
                "run `qp data flags`"
            )
        arrival = first_held.get(path.name)
        known = [day for day in (misses.get(path.name), arrival and arrival.day) if day]
        snap = parse_reg_ind(path, next_session=next_session, had_on=max(known, default=None))
        check_count(path.name, snap.symbols)
        snaps.append(snap)
    return RiskFlags(
        bad_windows=read_bad_windows(data_dir),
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
    sources = snapshots["source"].to_list()  # one file, one snapshot
    matches = set(rows["source"].to_list()) <= set(sources) and all(
        _digest(rows.filter(pl.col("source") == source)) == digest
        for source, digest in zip(sources, snapshots["digest"].to_list(), strict=True)
    )
    if not matches:
        raise FlagsUnavailable(f"risk flag rows and snapshots are from different builds: {rebuild}")
    try:
        bad_windows = read_bad_windows(data_dir)
    except RiskFlagError as error:
        raise FlagsUnavailable(str(error)) from error
    return RiskFlags(rows=rows, snapshots=snapshots, bad_windows=bad_windows)


def _newest(
    flags: RiskFlags,
    asof: date,
    *,
    next_session: Callable[[date], date],
    previous_session: Callable[[date], date],
) -> pl.DataFrame:
    """The snapshots in force on `asof`: of those usable by then, every version of the newest day.
    `FlagsUnavailable` if there is none, it is not fresh enough, or a file was known to be bad."""
    opened = datetime.combine(asof, SESSION_OPEN, IST)
    for window in flags.bad_windows:
        fixed = window.until
        if window.since < opened and (
            fixed is None or asof < _session(next_session, fixed.astimezone(IST).date())
        ):
            raise FlagsUnavailable(
                f"a REG_IND file or record was known to be bad at the open of {asof} "
                f"({window.error}): the flags are unknown, not clear"
            )
    usable = flags.snapshots.filter(pl.col("valid_from") <= asof)
    if usable.is_empty():
        raise FlagsUnavailable(f"no REG_IND snapshot usable on {asof}")
    newest = usable.filter(pl.col("as_of") == pl.col("as_of").max())
    published = newest["as_of"][0]
    # the last session on or before asof, then the session before it, whose file is needed
    last_session = _session(previous_session, _session(next_session, asof))
    needed = _session(previous_session, last_session)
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
    """Flagged rows in force on `asof`, the trade date (see `flagged_symbols`): the latest snapshot
    usable by then (valid_from <= asof), with every version of it in hand by then.

    A snapshot published on D is invisible on D and earlier. Raises `FlagsUnavailable` if there is
    none, or if it was published before the session preceding the last session on or before
    `asof` (staleness is measured from `as_of`, using the NSE calendar's two callables).
    For reporting only. Only flagged rows are returned, so a symbol absent from the result is not
    proof that it is clear: it may be missing from the snapshot altogether. Decisions use
    `flagged_symbols`, which checks that.
    """
    newest = _newest(flags, asof, next_session=next_session, previous_session=previous_session)
    return _in_force(flags, newest).unique(["symbol", "flag", "value"], maintain_order=True)


def _in_force(flags: RiskFlags, newest: pl.DataFrame) -> pl.DataFrame:
    return flags.rows.filter(pl.col("source").is_in(newest["source"].to_list()))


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
    `universe` that is not in it. With a revised file for the day, flagged in any version in hand
    by `asof` is flagged; a name, and a symbol that is not flagged, must be in every version.
    """
    newest = _newest(flags, asof, next_session=next_session, previous_session=previous_session)
    unknown_names = names - set.intersection(*map(set, newest["flags"].to_list()))
    if unknown_names or not names:
        raise UnknownFlags(unknown_names, asof)
    wanted = set(universe)
    frame = _in_force(flags, newest).filter(pl.col("flag").is_in(sorted(names)))
    flagged = set(frame["symbol"].to_list()) & wanted
    in_every_version = set.intersection(*map(set, newest["symbols"].to_list()))
    if unknown := wanted - flagged - in_every_version:
        raise UnknownSymbols(unknown, asof)
    return flagged
