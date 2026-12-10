"""Import one session's bhavcopy from the inbox folder (ADR 0013).

NSE's terms forbid automated downloads, so the owner drops bhavcopy files into
`QP_DATA_DIR/inbox/`. A file is removed from the inbox only after it is imported; the unchanged
copy stays under `raw/`.
"""

from datetime import date
from pathlib import Path

from qp.data.bhavcopy import date_in_name
from qp.data.store import has_day, import_file

INBOX = "inbox"


class MissingDataError(Exception):
    """No usable source file for a session."""


def find_in_inbox(data_dir: Path, day: date) -> Path | None:
    folder = data_dir / INBOX
    if not folder.is_dir():
        return None
    matches = sorted(p for p in folder.iterdir() if p.is_file() and date_in_name(p.name) == day)
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches)
        raise MissingDataError(f"{day}: {len(matches)} files in the inbox ({names}); keep one")
    return matches[0] if matches else None


def update_day(data_dir: Path, day: date) -> int:
    """Import the bhavcopy for `day`. Returns rows added; 0 if the day is already stored."""
    source = find_in_inbox(data_dir, day)
    if source is None:
        if has_day(data_dir, day):
            return 0
        raise MissingDataError(
            f"no bhavcopy for {day}: download it from NSE and put it in {data_dir / INBOX}"
        )
    added = import_file(source, data_dir)
    source.unlink()
    return added
