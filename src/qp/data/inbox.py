"""The drop-folder importer (P0-10) and the owner's list of outstanding downloads.

NSE's and niftyindices' terms forbid automated downloads (ADR 0014), so the owner saves each
reference file by hand into `QP_DATA_DIR/inbox/`. This module only reads files already on disk:
it recognises each one by name and content, files it unchanged under `raw/` in the layout the
first 222 files were filed in by hand, and logs its SHA-256 in `raw/manifest_manual.csv`.

Nothing is deleted. A broken or unknown file moves to `inbox/rejected/` with a `.reason.txt`; a
file already filed moves to `inbox/duplicates/`. Files already in `raw/` are never touched.
"""

import csv
import hashlib
import io
import math
import os
import re
import shutil
import time
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Literal

import polars as pl
from filelock import Timeout

from qp.data.bhavcopy import BhavcopyError, parse
from qp.data.store import ConflictError, import_file

INBOX = "inbox"
MANIFEST = "manifest_manual.csv"
MANIFEST_COLUMNS = ["path", "original_name", "bytes", "sha256", "source", "retrieved_at"]
NSE = "nse_manual"
NIFTYINDICES = "niftyindices_manual"
REFERENCE_MAX_AGE = timedelta(days=35)  # the reference files are refreshed monthly
INDEX_MAX_AGE = timedelta(days=45)
FIRST_CORPORATE_ACTION_YEAR = 2005
UNFINISHED = (".crdownload", ".part", ".tmp", ".download", ".partial")
MONTHS = {
    m: i
    for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}
DATE = re.compile(r"^(\d{1,2})[- ]([A-Za-z]{3})[- ](\d{4})$")
ISIN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")

Status = Literal["filed", "duplicate", "rejected", "deferred", "skipped"]


class InboxError(Exception):
    """The inbox or the owner-downloads list cannot be used."""


class Rejected(Exception):  # noqa: N818 - a verdict on one file, not an error of the run
    """A file is unknown or broken; the message is the reason written beside it."""


@dataclass(frozen=True)
class Outcome:
    name: str
    status: Status
    detail: str


@dataclass(frozen=True)
class Plan:
    """Where a recognised file goes, relative to `raw/`, and who published it."""

    kind: str
    folder: PurePosixPath
    source: str


# ---- reading --------------------------------------------------------------------------------


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _table(path: Path, required: set[str]) -> tuple[list[str], list[list[str]]]:
    """Header (stripped, upper-cased) and data rows of a CSV file. Raises Rejected."""
    raw = path.read_bytes()
    if not raw.strip():
        raise Rejected("file is empty")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError as error:
            raise Rejected("not a text file") from error
    try:
        rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    except csv.Error as error:
        raise Rejected(f"not a readable CSV file ({error})") from error
    header = [c.strip().upper() for c in rows[0]] if rows else []
    if missing := sorted(required - set(header)):
        raise Rejected(f"unexpected columns: missing {missing}; first row reads {header[:6]}")
    if len(rows) < 2:  # noqa: PLR2004
        raise Rejected("no rows below the header")
    return header, rows[1:]


def _column(header: list[str], rows: list[list[str]], name: str) -> list[str]:
    index = header.index(name)
    return [r[index].strip() if index < len(r) else "" for r in rows]


def _date(value: str, what: str, *, allow_dash: bool = False) -> date | None:
    text = value.strip()
    if allow_dash and text in {"", "-"}:
        return None
    match = DATE.match(text)
    month = MONTHS.get(match[2].upper()) if match else None
    if not match or not month:
        raise Rejected(f"{what}: bad date {value!r}")
    try:
        return date(int(match[3]), month, int(match[1]))
    except ValueError as error:
        raise Rejected(f"{what}: bad date {value!r}") from error


def _dates(
    header: list[str], rows: list[list[str]], name: str, *, dash: bool = False
) -> list[date]:
    found = [_date(v, f"{name} column", allow_dash=dash) for v in _column(header, rows, name)]
    return [d for d in found if d is not None]


def _numbers(values: list[str], what: str) -> None:
    for value in values:
        try:
            ok = 0 < float(value.replace(",", "")) < math.inf
        except ValueError:
            ok = False
        if not ok:
            raise Rejected(f"{what}: {value!r} is not a positive number")


def _short_year_date(text: str) -> date:
    try:
        return datetime.strptime(text, "%d%m%y").date()  # noqa: DTZ007
    except ValueError as error:
        raise Rejected(f"the date in the file name ({text}) is not a date") from error


# ---- one validator per kind -----------------------------------------------------------------


def _reference(kind: str, retrieved: date) -> PurePosixPath:
    return PurePosixPath("reference") / kind / retrieved.isoformat()


def _plan_symbols(path: Path, retrieved: date, kind: str, required: set[str]) -> Plan:
    header, rows = _table(path, required)
    if kind == "EQUITY_L":
        isins = _column(header, rows, "ISIN NUMBER")
        if not all(ISIN.match(v) for v in isins):
            raise Rejected("ISIN NUMBER holds a value that is not an ISIN")
    return Plan(kind, _reference(kind, retrieved), NSE)


def _plan_equity_l(path: Path, retrieved: date, _: re.Match[str]) -> Plan:
    return _plan_symbols(path, retrieved, "EQUITY_L", {"SYMBOL", "NAME OF COMPANY", "ISIN NUMBER"})


def _plan_etf(path: Path, retrieved: date, _: re.Match[str]) -> Plan:
    return _plan_symbols(
        path,
        retrieved,
        "eq_etfseclist",
        {"SYMBOL", "UNDERLYING ASSET", "SECURITYNAME", "ISINNUMBER"},
    )


def _plan_dated_list(kind: str, required: set[str], date_column: str) -> Callable[..., Plan]:
    def plan(path: Path, retrieved: date, _: re.Match[str]) -> Plan:
        header, rows = _table(path, required)
        _dates(header, rows, date_column)
        return Plan(kind, _reference(kind, retrieved), NSE)

    return plan


def _plan_delisted(path: Path, retrieved: date, _: re.Match[str]) -> Plan:
    try:
        with zipfile.ZipFile(path) as book:
            names = set(book.namelist())
            if "xl/workbook.xml" not in names:
                raise Rejected("not an Excel workbook (no xl/workbook.xml)")
            strings = book.read("xl/sharedStrings.xml").decode("utf-8", "replace")
    except (zipfile.BadZipFile, KeyError) as error:
        raise Rejected("not an Excel workbook (cannot open it as .xlsx)") from error
    texts = {t.strip().upper() for t in re.findall(r"<t[^>]*>([^<]*)</t>", strings)}
    if missing := sorted({"SYMBOL", "ISIN", "COMPANY NAME", "DELISTED DATE"} - texts):
        raise Rejected(f"unexpected columns: missing {missing}")
    return Plan("delisted", _reference("delisted", retrieved), NSE)


def _plan_holidays(path: Path, _: date, __: re.Match[str]) -> Plan:
    header, rows = _table(path, {"DATE", "DESCRIPTION"})
    _dates(header, rows, "DATE")
    return Plan("holidays", PurePosixPath("reference/holidays"), NSE)


def _plan_reg_ind(path: Path, _: date, match: re.Match[str]) -> Plan:
    _short_year_date(match[1])
    _table(path, {"SYMBOL", "SERIES", "GSM"})
    return Plan("reg_ind", PurePosixPath("surveillance/reg_ind"), NSE)


def _plan_corporate_actions(path: Path, _: date, match: re.Match[str]) -> Plan:
    first = date(int(match[3]), int(match[2]), int(match[1]))
    last = date(int(match[6]), int(match[5]), int(match[4]))
    header, rows = _table(path, {"SYMBOL", "PURPOSE", "EX-DATE"})
    days = _dates(header, rows, "EX-DATE", dash=True)
    if days and not first <= min(days) <= max(days) <= last:
        raise Rejected(f"ex-dates {min(days)} to {max(days)} are outside the file name's range")
    return Plan("corporate_actions", PurePosixPath("corporate_actions/equity"), NSE)


def _folder_name(index: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", index.upper()).strip("_")


def _plan_index(path: Path, _: date, match: re.Match[str]) -> Plan:
    index, flavour = match["index"], match["flavour"]
    first = datetime.strptime(match["first"], "%d%m%Y").date()  # noqa: DTZ007
    last = datetime.strptime(match["last"], "%d%m%Y").date()  # noqa: DTZ007
    if flavour == "PR":
        header, rows = _table(path, {"INDEX NAME", "DATE", "OPEN", "HIGH", "LOW", "CLOSE"})
        value, name = "CLOSE", "close"
    else:
        header, rows = _table(path, {"INDEXNAME", "DATE", "TOTAL RETURNS INDEX"})
        value, name = "TOTAL RETURNS INDEX", "total returns index"
    names = set(_column(header, rows, header[0]))
    if {n.upper() for n in names} != {index.upper()}:
        raise Rejected(
            f"index name in the rows ({sorted(names)}) is not {index!r}, the file name's"
        )
    days = [_index_date(v) for v in _column(header, rows, "DATE")]
    if len(set(days)) != len(days):
        raise Rejected("duplicate dates")
    if min(days) < first or max(days) > last:
        raise Rejected(f"dates {min(days)} to {max(days)} are outside the file name's range")
    _numbers(_column(header, rows, value), name)
    return Plan(
        f"index_{flavour}",
        PurePosixPath("index_history") / _folder_name(index) / flavour,
        NIFTYINDICES,
    )


def _index_date(value: str) -> date:
    return _date(value, "Date column") or date.min  # never None: dashes are not allowed here


def _plan_vix(path: Path, _: date, match: re.Match[str]) -> Plan:
    first = date(int(match[3]), int(match[2]), int(match[1]))
    last = date(int(match[6]), int(match[5]), int(match[4]))
    header, rows = _table(path, {"DATE", "OPEN", "HIGH", "LOW", "CLOSE", "PREV. CLOSE"})
    days = _dates(header, rows, "DATE")
    if len(set(days)) != len(days):
        raise Rejected("duplicate dates")
    if min(days) < first or max(days) > last:
        raise Rejected(f"dates {min(days)} to {max(days)} are outside the file name's range")
    _numbers(_column(header, rows, "CLOSE"), "close")
    return Plan("index_vix", PurePosixPath("index_history/INDIA_VIX"), NIFTYINDICES)


def _plan_bhavcopy(path: Path, _: date, __: re.Match[str]) -> Plan:
    try:
        frame = parse(path)
    except (BhavcopyError, pl.exceptions.PolarsError, zipfile.BadZipFile, OSError) as error:
        raise Rejected(f"not a valid bhavcopy: {error}") from error
    return Plan("bhavcopy", PurePosixPath("bhavcopy") / str(frame["date"][0].year), NSE)


COPY = r"(?: \(\d+\))?"  # a browser adds " (1)" when the name is taken
DAY = r"(\d{2})-(\d{2})-(\d{4})"
# (pattern on the file name, validator). The name picks the kind; the content must then agree.
DETECTORS: list[tuple[re.Pattern[str], Callable[[Path, date, re.Match[str]], Plan]]] = [
    (re.compile(rf"^EQUITY_L{COPY}\.csv$", re.I), _plan_equity_l),
    (re.compile(rf"^eq_etfseclist{COPY}\.csv$", re.I), _plan_etf),
    (
        re.compile(rf"^namechange{COPY}\.csv$", re.I),
        _plan_dated_list(
            "namechange",
            {"SYMBOL", "OLD NAME OF THE COMPANY", "NEW NAME OF THE COMPANY", "EFFECTIVE DATE"},
            "EFFECTIVE DATE",
        ),
    ),
    (
        re.compile(rf"^symbolchange{COPY}\.csv$", re.I),
        _plan_dated_list(
            "symbolchange",
            {"NAME OF THE COMPANY", "OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"},
            "EFFECTIVE DATE",
        ),
    ),
    (re.compile(r"^(?:copy_of_)?list_of_(?:companies_)?delisted.*\.xlsx$", re.I), _plan_delisted),
    (re.compile(r"^NSE_trading_holidays.*\.csv$", re.I), _plan_holidays),
    (re.compile(rf"^REG_IND(\d{{6}}){COPY}\.csv$", re.I), _plan_reg_ind),
    (re.compile(rf"^CF-CA-equities-{DAY}-to-{DAY}{COPY}\.csv$", re.I), _plan_corporate_actions),
    (
        re.compile(
            r"^(?P<index>.+?)_Historical_(?P<flavour>PR|TR)_"
            rf"(?P<first>\d{{8}})to(?P<last>\d{{8}}){COPY}\.csv$",
            re.I,
        ),
        _plan_index,
    ),
    (re.compile(rf"^hist_india_vix_-{DAY}-to-{DAY}{COPY}\.csv$", re.I), _plan_vix),
    (re.compile(r"^cm\d{2}[A-Za-z]{3}\d{4}bhav\.csv(\.zip)?$", re.I), _plan_bhavcopy),
    (re.compile(r"^BhavCopy_NSE_CM_\d_\d_\d_\d{8}_.*\.(csv|zip)$", re.I), _plan_bhavcopy),
]


def classify(path: Path, retrieved: date) -> Plan:
    """Recognise a file by name, then check its content. Raises Rejected with the reason."""
    for pattern, validate in DETECTORS:
        if match := pattern.search(path.name):
            try:
                return validate(path, retrieved, match)
            except (ValueError, OSError) as error:  # a validator slip must not lose the file
                raise Rejected(f"unreadable: {error}") from error
    raise Rejected(
        "unknown file: the name matches none of the reference files "
        "(see docs/owner-downloads.md); keep the original name"
    )


# ---- manifest -------------------------------------------------------------------------------


def read_manifest(data_dir: Path) -> list[dict[str, str]]:
    path = data_dir / "raw" / MANIFEST
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _append_manifest(data_dir: Path, record: dict[str, str]) -> None:
    """Append one row, following the file's own line endings. Earlier rows are never rewritten."""
    path = data_dir / "raw" / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_bytes() if path.exists() else b""
    ending = "\r\n" if b"\r\n" in existing else "\n"
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator=ending)
    if not existing:
        writer.writerow(MANIFEST_COLUMNS)
    elif not existing.endswith(b"\n"):
        buffer.write(ending)
    writer.writerow([record[c] for c in MANIFEST_COLUMNS])
    with path.open("ab") as handle:
        handle.write(buffer.getvalue().encode("utf-8"))


def _known(data_dir: Path) -> dict[str, str]:
    """sha256 -> raw path, for every manifest row whose file is still in place. Only this log
    counts: the store's own bhavcopy log is written before prices_daily is, so it proves nothing."""
    known: dict[str, str] = {}
    for row in read_manifest(data_dir):
        path, digest = row.get("path"), row.get("sha256")
        if path and digest and (data_dir / path).is_file():
            known.setdefault(digest, path)
    return known


# ---- filing ---------------------------------------------------------------------------------


def _move_aside(source: Path, folder: Path, reason: str | None) -> Path:
    """Move `source` into `folder` under a free name; an existing file is never overwritten."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    counter = 1
    while target.exists():
        counter += 1
        target = folder / f"{source.stem} ({counter}){source.suffix}"
    shutil.move(str(source), target)
    if reason is not None:
        target.with_name(target.name + ".reason.txt").write_text(reason + "\n", encoding="utf-8")
    return target


def _file_unchanged(source: Path, destination: Path, digest: str) -> Path:
    """Copy to `destination` (or `<stem>-<sha8><suffix>` if that name holds other content)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination = destination.with_name(f"{destination.stem}-{digest[:8]}{destination.suffix}")
    if destination.exists():
        return destination  # same name and same hash prefix: already filed
    temporary = destination.with_name(destination.name + ".part")
    shutil.copyfile(source, temporary)
    if _sha256(temporary.read_bytes()) != digest:
        temporary.unlink()
        raise OSError(f"copy of {source.name} does not match its checksum")
    os.replace(temporary, destination)
    return destination


def _retrieved(path: Path) -> datetime:
    """When the owner downloaded it: the file's modified time (a browser sets it on save)."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(microsecond=0)


@dataclass(frozen=True)
class Candidate:
    """One inbox file, read once: its bytes, checksum, kind and download time."""

    path: Path
    content: bytes
    digest: str
    plan: Plan
    when: datetime

    def record(self, filed: Path, data_dir: Path) -> None:
        _append_manifest(
            data_dir,
            {
                "path": filed.relative_to(data_dir).as_posix(),
                "original_name": self.path.name,
                "bytes": str(len(self.content)),
                "sha256": self.digest,
                "source": self.plan.source,
                "retrieved_at": self.when.isoformat(),
            },
        )


def _is_unfinished(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith(("~$", ".")) or name.endswith(UNFINISHED) or name == "desktop.ini"


def process_inbox(
    data_dir: Path,
    *,
    bhavcopy_lock: Callable[[], AbstractContextManager[object]],
    settle_seconds: float = 10.0,
) -> list[Outcome]:
    """File every file in `inbox/` (not its sub-folders). Safe to repeat.

    `bhavcopy_lock` returns the lock that guards `prices_daily` (the daily run's); bhavcopy
    files wait in the inbox while it is held, and everything else is filed regardless."""
    folder = data_dir / INBOX
    if not folder.is_dir():
        return []
    outcomes: list[Outcome] = []
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        if _is_unfinished(path):
            outcomes.append(Outcome(path.name, "skipped", "still downloading or not a data file"))
        elif settle_seconds > 0 and time.time() - path.stat().st_mtime < settle_seconds:
            outcomes.append(Outcome(path.name, "skipped", "saved a moment ago; run again"))
        else:
            try:
                outcomes.append(_handle(data_dir, path, bhavcopy_lock))
            except Exception as error:
                detail = f"{type(error).__name__}: {error}; left where it is"
                outcomes.append(Outcome(path.name, "skipped", detail))
    return outcomes


def _reject(data_dir: Path, path: Path, reason: str) -> Outcome:
    _move_aside(path, data_dir / INBOX / "rejected", reason)
    return Outcome(path.name, "rejected", reason)


def _duplicate(data_dir: Path, path: Path, of: str) -> Outcome:
    _move_aside(path, data_dir / INBOX / "duplicates", None)
    return Outcome(path.name, "duplicate", f"identical to {of}")


def _handle(
    data_dir: Path, path: Path, bhavcopy_lock: Callable[[], AbstractContextManager[object]]
) -> Outcome:
    when = _retrieved(path)
    try:
        content = path.read_bytes()
        plan = classify(path, when.date())
    except Rejected as problem:
        return _reject(data_dir, path, str(problem))
    except OSError as error:
        return Outcome(path.name, "skipped", f"cannot read it now ({error}); try again")
    item = Candidate(path, content, _sha256(content), plan, when)
    if (known := _known(data_dir).get(item.digest)) is not None:
        if plan.kind != "bhavcopy":  # a re-download is a fresh retrieval of the same bytes
            item.record(data_dir / known, data_dir)
        return _duplicate(data_dir, path, known)
    if plan.kind == "bhavcopy":
        return _file_bhavcopy(data_dir, item, bhavcopy_lock)
    return _file_reference(data_dir, item)


def _file_reference(data_dir: Path, item: Candidate) -> Outcome:
    target = data_dir / "raw" / item.plan.folder / item.path.name
    if target.is_file() and _sha256(target.read_bytes()) == item.digest:
        # filed by hand before it was logged: log it, keep the one copy
        if not _in_manifest(data_dir, target):
            item.record(target, data_dir)
        return _duplicate(data_dir, item.path, target.relative_to(data_dir).as_posix())
    try:
        filed = _file_unchanged(item.path, target, item.digest)
    except OSError as error:
        return Outcome(item.path.name, "skipped", f"could not file it ({error}); left in the inbox")
    if not _in_manifest(data_dir, filed):
        item.record(filed, data_dir)
    item.path.unlink()  # the verified copy is in raw/; this is the move's second half
    return Outcome(item.path.name, "filed", filed.relative_to(data_dir).as_posix())


def _in_manifest(data_dir: Path, filed: Path) -> bool:
    relative = filed.relative_to(data_dir).as_posix()
    return any(r.get("path") == relative for r in read_manifest(data_dir))


def _file_bhavcopy(
    data_dir: Path, item: Candidate, lock: Callable[[], AbstractContextManager[object]]
) -> Outcome:
    """A bhavcopy is imported into prices_daily (which also keeps the raw copy); only the daily
    run and this import write there, so it needs the daily run's lock."""
    name = item.path.name
    try:
        with lock():
            try:
                added = import_file(item.path, data_dir)
            except (BhavcopyError, ConflictError, pl.exceptions.PolarsError) as error:
                return _reject(data_dir, item.path, f"not imported: {error}")
    except Timeout:
        return Outcome(name, "deferred", "the daily run holds the lock; run again later")
    except OSError as error:
        return Outcome(name, "skipped", f"could not import it ({error}); left in the inbox")
    kept = data_dir / "raw" / item.plan.folder / name
    if not kept.is_file() and added == 0:
        # the day is stored from another file: keep this one too, unchanged
        try:
            kept = _file_unchanged(item.path, kept, item.digest)
        except OSError as error:
            return Outcome(name, "skipped", f"could not file it ({error}); left in the inbox")
    if not kept.is_file() or kept.read_bytes() != item.content:
        return Outcome(name, "skipped", f"raw copy {kept} is missing; left in the inbox")
    if not _in_manifest(data_dir, kept):
        item.record(kept, data_dir)
    item.path.unlink()
    return Outcome(name, "filed", f"{kept.relative_to(data_dir).as_posix()} ({added} rows added)")


# ---- qp data todo ---------------------------------------------------------------------------

CHECKS = {
    "reference",
    "holidays",
    "corporate_actions",
    "index",
    "index_flat",
    "reg_ind",
    "verification",
    "manual",
}
TAG = re.compile(r"<!--\s*todo:\s*(\w+)(?:\s+(\w+))?\s*-->")


@dataclass(frozen=True)
class TodoItem:
    section: str
    label: str
    where: str
    check: str
    arg: str


@dataclass(frozen=True)
class TodoStatus:
    item: TodoItem
    reason: str  # empty when nothing is outstanding


def parse_todo(text: str) -> list[TodoItem]:
    """Read the checks tagged `<!-- todo: <check> [arg] -->` out of docs/owner-downloads.md."""
    items: list[TodoItem] = []
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        match = TAG.search(line)
        if not match:
            continue
        check, arg = match[1], match[2] or ""
        if check not in CHECKS:
            raise InboxError(f"unknown check {check!r} in {line.strip()!r}")
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            at = next(i for i, c in enumerate(cells) if TAG.search(c))
            label = TAG.sub("", cells[at]).strip()
            where = cells[at + 1] if at + 1 < len(cells) else ""
        else:
            label = (
                re.sub(r"^\s*(?:[-*]|\d+\.)\s*", "", line[: match.start()])
                .replace("**", "")
                .strip()
            )
            where = ""
        items.append(TodoItem(section, label, where, check, arg))
    return items


def manual_items(items: list[TodoItem]) -> list[TodoItem]:
    """Tasks no file can prove done (the emails)."""
    return [i for i in items if i.check == "manual"]


def _stamp(row: dict[str, str]) -> date | None:
    try:
        return date.fromisoformat(row["retrieved_at"][:10])
    except ValueError:
        return None


def _range_end(name: str) -> date | None:
    """Last day a file name claims to cover, for the three layouts the sites use."""
    match = re.search(r"to-?(\d{2})-?(\d{2})-?(\d{4})", name)
    if not match:
        return None
    text = (match[3], match[2], match[1])
    try:
        return date(int(text[0]), int(text[1]), int(text[2]))
    except ValueError:
        return None


def _under(rows: list[dict[str, str]], prefix: str) -> list[dict[str, str]]:
    return [r for r in rows if r["path"].startswith(prefix)]


def _stale_reference(rows: list[dict[str, str]], prefix: str, today: date) -> str:
    found = _under(rows, prefix)
    if not found:
        return "never downloaded"
    stamps = [s for s in map(_stamp, found) if s]
    latest = max(stamps) if stamps else None
    if latest is None or today - latest > REFERENCE_MAX_AGE:
        return f"last downloaded {latest or 'at an unknown date'}: refresh (monthly)"
    return ""


def _check_holidays(rows: list[dict[str, str]], today: date) -> str:
    if any(
        str(today.year) in Path(r["path"]).name for r in _under(rows, "raw/reference/holidays/")
    ):
        return ""
    return f"no holiday list for {today.year}"


def _check_corporate_actions(rows: list[dict[str, str]], today: date) -> str:
    found = _under(rows, "raw/corporate_actions/equity/")
    years: set[int] = set()
    for r in found:
        if m := re.search(r"CF-CA-equities-\d{2}-\d{2}-(\d{4})-to-\d{2}-\d{2}-(\d{4})", r["path"]):
            years.update(range(int(m[1]), int(m[2]) + 1))
    absent = [str(y) for y in range(FIRST_CORPORATE_ACTION_YEAR, today.year + 1) if y not in years]
    if absent:
        return f"missing years: {', '.join(absent)}"
    ends = [e for r in found if (e := _range_end(r["path"]))]
    if not ends or today - max(ends) > REFERENCE_MAX_AGE:
        return f"current year ends {max(ends) if ends else '?'}: download it again"
    return ""


def _check_index(rows: list[dict[str, str]], folder: str, flat: bool, today: date) -> str:
    base = f"raw/index_history/{folder}/"
    flavours = [""] if flat else ["PR", "TR"]
    problems = []
    for flavour in flavours:
        found = _under(rows, base + (f"{flavour}/" if flavour else ""))
        if not found:
            problems.append(f"no {flavour or 'history'} files")
            continue
        ends = [e for r in found if (e := _range_end(r["path"]))]
        if not ends or today - max(ends) > INDEX_MAX_AGE:
            problems.append(f"{flavour or 'history'} ends {max(ends) if ends else '?'}: top it up")
    return "; ".join(problems)


def outstanding(
    items: list[TodoItem], rows: list[dict[str, str]], today: date, verification_list: bool
) -> list[TodoStatus]:
    """Every checkable item with the reason it is outstanding ('' if done). The emails are not
    here: no file shows they were sent (see `manual_items`)."""
    statuses = []
    for item in items:
        if item.check == "manual":
            continue
        if item.check == "reference":
            reason = _stale_reference(rows, f"raw/reference/{item.arg}/", today)
        elif item.check == "reg_ind":
            reason = _stale_reference(rows, "raw/surveillance/reg_ind/", today)
        elif item.check == "holidays":
            reason = _check_holidays(rows, today)
        elif item.check == "corporate_actions":
            reason = _check_corporate_actions(rows, today)
        elif item.check in {"index", "index_flat"}:
            reason = _check_index(rows, item.arg, item.check == "index_flat", today)
        else:  # verification
            reason = (
                "see docs/owner-downloads-verification.md (the importer cannot tell which are done)"
                if verification_list
                else "waiting for P0-13 to generate the list"
            )
        statuses.append(TodoStatus(item, reason))
    return statuses
