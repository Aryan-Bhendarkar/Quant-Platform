"""PROTECTED. The trial ledger: `docs/research/trial_ledger.csv`, append-only (CLAUDE.md rule 4).

`append` is the only writer. Under a file lock it reads the file, checks it, and puts in its place a
copy with one row added, so a crash leaves either the old file or the new one, never a part row, and
the earlier rows are carried byte for byte. A file that does not read cleanly is refused, never
repaired, and a missing one is never started afresh: either would lower the trial count.

`trials` is the number of backtests a row declares; the count is their sum. `trial_sharpes_json`
holds the annualised Sharpe ratios seen.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from filelock import FileLock

COLUMNS = (
    "run_id",
    "timestamp_utc",
    "strategy",
    "strategy_version",
    "params_json",
    "author",
    "sharpe_wf",
    "dsr",
    "max_dd",
    "passed",
    "notes",
    "coverage",
    "status",
    "trials",
    "trial_sharpes_json",
)
REAL_FILE = Path(__file__).resolve().parents[3] / "docs" / "research" / "trial_ledger.csv"
# Honoured only inside a pytest process: no other process can point the count at a shorter file.
FILE_ENV = "QP_LEDGER_FILE"
_LOCK_SECONDS = 60
_REPLACE_TRIES = 50


class LedgerError(Exception):
    """The ledger cannot be read or written, so no trial may be run."""


def _testing() -> bool:
    return "pytest" in sys.modules


def default_path() -> Path:
    if _testing():
        return Path(os.environ.get(FILE_ENV) or Path(tempfile.gettempdir()) / "qp-no-ledger.csv")
    return REAL_FILE


def _refuse_real_in_tests(path: Path) -> None:
    if _testing() and path.resolve() == REAL_FILE.resolve():
        raise LedgerError("a test may not write the real trial ledger")


def _lock(path: Path) -> FileLock:
    return FileLock(f"{path}.lock", timeout=_LOCK_SECONDS)


def _line(values: Sequence[object]) -> bytes:
    text = io.StringIO()
    csv.writer(text, lineterminator="\n").writerow(values)
    return text.getvalue().encode("utf-8")


def _parse(path: Path, content: bytes) -> list[dict[str, str]]:
    if not content.endswith(b"\n"):
        raise LedgerError(f"{path}: the last line is cut short")
    try:
        lines = list(csv.reader(io.StringIO(content.decode("utf-8"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error) as error:
        raise LedgerError(f"{path}: {error}") from error
    if not lines or tuple(lines[0]) != COLUMNS:
        raise LedgerError(f"{path}: the header is not {','.join(COLUMNS)}")
    rows = []
    for number, line in enumerate(lines[1:], start=2):
        if len(line) != len(COLUMNS):
            raise LedgerError(f"{path}: line {number} has {len(line)} fields")
        row = dict(zip(COLUMNS, line, strict=True))
        if not row["trials"].isdigit():
            raise LedgerError(f"{path}: line {number} has no usable trial count")
        rows.append(row)
    return rows


def _content(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise LedgerError(f"{path}: {error}") from error


def read(path: Path) -> list[dict[str, str]]:
    return _parse(path, _content(path))


def create(path: Path) -> None:
    """A new, empty ledger. Never over an existing file."""
    _refuse_real_in_tests(path)
    try:
        with path.open("xb") as handle:
            handle.write(_line(COLUMNS))
    except OSError as error:
        raise LedgerError(f"{path}: {error}") from error


def append(
    path: Path,
    row: Mapping[str, object],
    check: Callable[[list[dict[str, str]]], None] | None = None,
) -> None:
    """Add one row. Every column must be given. `check` sees the earlier rows under the same lock
    and raises to refuse the row."""
    _refuse_real_in_tests(path)
    if set(row) != set(COLUMNS):
        raise LedgerError(f"a row needs exactly the columns {','.join(COLUMNS)}")
    values = [" ".join(str(row[name]).splitlines()) for name in COLUMNS]
    if not path.is_file():  # before the lock, which would otherwise create beside nothing
        raise LedgerError(f"{path}: no ledger; it is never started afresh")
    with _lock(path):
        old = _content(path)
        rows = _parse(path, old)
        if check:
            check(rows)
        new = old + _line(values)
        _parse(path, new)
        _replace(path, new)


def _replace(path: Path, content: bytes) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.stem, suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        for attempt in range(_REPLACE_TRIES):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:  # Windows: somebody has the file open for a moment
                if attempt == _REPLACE_TRIES - 1:
                    raise
                time.sleep(0.1)
    finally:
        temporary.unlink(missing_ok=True)


def trials_in(rows: Sequence[Mapping[str, str]]) -> int:
    return sum(int(row["trials"]) for row in rows)


def sharpes_in(rows: Sequence[Mapping[str, str]]) -> list[float]:
    out: list[float] = []
    for row in rows:
        try:
            out += [float(v) for v in json.loads(row["trial_sharpes_json"] or "[]")]
        except (ValueError, TypeError) as error:
            raise LedgerError(f"run {row['run_id']}: unreadable trial Sharpe ratios") from error
    return out
