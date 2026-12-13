"""Search NSE's circular archive (P0-16, under ADR 0017).

NSE publishes a machine-readable index of its circulars. Each row carries the date, the issuing
department, the subject line and a direct link to the PDF, so the circulars that changed a cost
rate can be *found* by reading subject lines over a date range instead of guessed by number.

Every request goes through `qp.data.nse_web` (4 a minute, one at a time, 60 per run). Nothing
here parses a PDF: this module finds candidates and downloads them, and a human reads the body.

## Two traps this module exists to close

**The endpoint silently ignores a misspelled range.** Measured 2026-12-13: `?fromDate=01-01-2008&
toDate=31-03-2008` returns 516 rows spanning 2008-01-01 to 2008-03-31, but `?from_date=...&
to_date=...` returns 178 rows spanning the last seven days — with HTTP 200 and no error. A
session that used the wrong spelling would believe it had searched 2008 and would conclude, with
a straight face, that no transaction-charge circular exists. So `index()` asserts the range the
response *echoes* is the range asked for, and that every row falls inside it, and refuses the
result otherwise.

**A window can be capped.** The response carries no total, so a window that comes back at the row
limit may have been truncated — and a truncated window silently drops a rate boundary, which
makes the previous rate look as if it stayed in force. That is the worst failure available here: a
wrong rate with a correct-looking citation. `search()` therefore splits any window that returns
`WINDOW_ROW_LIMIT` rows or more and refuses to proceed if a single day is still at the limit.

Department codes changed case over the years (`cmtr` in 2008, `CMTR` in 2026), so all matching
here is case-insensitive.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from qp.data.nse_web import NseBlockedError, fetch, is_nse

INDEX_URL: Final = "https://www.nseindia.in/api/circulars"
DATE_FORMAT: Final = "%d-%m-%Y"
ROW_DATE_FORMAT: Final = "%Y%m%d"

# Measured 2026-12-13: a whole year comes back in one response — 6,788 rows for 2026, 1,832 for
# 2008, 1,295 for 2005 — so there is no cap anywhere near a year's worth, and one request per year
# covers the archive. The splitter below stays as a safety net in case NSE introduces one; it is
# set above the largest response seen, not at it, so it does not fire needlessly.
WINDOW_ROW_LIMIT: Final = 9000
DEFAULT_WINDOW_DAYS: Final = 366
ARCHIVE_STARTS: Final = date(2005, 1, 3)  # the earliest row the index returns

# Subject lines that announce a charge change. Deliberately broad: a false positive costs one
# PDF download, a false negative costs a wrong rate in config/costs.yaml, which prices every
# backtest. Err towards reading too many PDFs.
COST_SUBJECT: Final = re.compile(
    r"transaction\s+charge|turnover\s+charge|trading\s+charge|transaction\s+fee"
    r"|securities\s+transaction\s+tax|\bstt\b|stamp\s+dut|sebi\s+turnover"
    r"|regulatory\s+fee|investor\s+protection\s+fund|\bipft\b"
    r"|charge(?:s|able)?\s+(?:structure|payable|levied)|revision\s+in\s+charge"
    r"|clearing\s+charge|depository\s+charge|dematerialisation\s+charge",
    re.IGNORECASE,
)

# Segments we do not trade (CLAUDE.md rule 9: NSE cash equity and approved ETFs only). NSE issues
# far more charge circulars for derivatives than for the cash market, so these are filtered out by
# **subject**, not by department.
#
# Filtering by department would have been wrong, and nearly was: the single most relevant circular
# in the archive — "Reduction in Transaction charges payable in respect of Capital Market Segment",
# NSE/faac/6665, 2005-09-20 — comes from `faac`, a finance desk that an allowlist built from the
# obvious trading departments (cmtr, memb, cmpt) would have dropped. NSE has moved these between
# desks over 20 years; `faac` and `fatax` issue most of the older ones. The subject line says which
# segment a charge applies to, and that is what actually matters.
NON_CASH_SUBJECT: Final = re.compile(
    r"futures\s+and\s+options|\bf\s*&\s*o\b|\bfno\b|derivative|\boptions?\s+contract"
    r"|currency|commodit|electronic\s+gold|\begr\b|interest\s+rate\s+future"
    r"|\bwdm\b|wholesale\s+debt|debt\s+segment|corporate\s+bond|\bslb\b"
    r"|securities\s+lending|mutual\s+fund|\bmfss\b|\bsme\b|offer\s+for\s+sale"
    r"|negotiated\s+trade|tri[-\s]?party\s+repo",
    re.IGNORECASE,
)


class CircularsError(Exception):
    """The index could not be trusted; nothing was returned. Never a partial answer."""


@dataclass(frozen=True)
class Circular:
    """One row of the index. `day` is the circular's own date, which is usually weeks before the
    change takes effect: the effective date is in the PDF body and must be read from there."""

    number: str
    display_no: str
    day: date
    department: str
    category: str
    subject: str
    file_name: str
    url: str

    @property
    def matches_cost(self) -> bool:
        """The subject announces a charge change."""
        return bool(COST_SUBJECT.search(self.subject))

    @property
    def is_cash_equity(self) -> bool:
        """The subject does not name a segment we do not trade. A subject that names no segment at
        all counts as in scope: the PDF has to be read to find out, and reading one PDF too many is
        cheaper than missing a rate boundary."""
        return not NON_CASH_SUBJECT.search(self.subject)

    def as_row(self) -> dict[str, str]:
        return {
            "circular": self.display_no,
            "date": self.day.isoformat(),
            "department": self.department,
            "subject": " ".join(self.subject.split()),
            "url": self.url,
        }


def _day(value: object, fmt: str, what: str) -> date:
    try:
        return datetime.strptime(str(value), fmt).date()  # noqa: DTZ007 (a calendar date)
    except (ValueError, TypeError) as error:
        raise CircularsError(f"{what}: {value!r} is not a date in {fmt}") from error


def _row(entry: dict[str, Any]) -> Circular:
    url = str(entry.get("circFilelink") or "")
    if not url.startswith("https://") or not is_nse(url):
        raise CircularsError(f"circular {entry.get('circNumber')!r}: link is not an NSE URL: {url}")
    return Circular(
        number=str(entry.get("circNumber") or ""),
        display_no=str(entry.get("circDisplayNo") or ""),
        day=_day(entry.get("cirDate"), ROW_DATE_FORMAT, "cirDate"),
        department=str(entry.get("fileDept") or "").lower(),
        category=str(entry.get("circCategory") or ""),
        subject=str(entry.get("sub") or ""),
        file_name=str(entry.get("circFilename") or ""),
        url=url,
    )


def index(transport: Any, start: date, end: date) -> list[Circular]:
    """One request: the circulars NSE lists between `start` and `end`, inclusive.

    Refuses the whole result — rather than returning part of it — if the response echoes a
    different range than the one asked for, or if any row falls outside it. The endpoint answers
    HTTP 200 to a misspelled parameter and quietly substitutes the last seven days, so this check
    is the difference between a search and a false negative.
    """
    if start > end:
        raise CircularsError(f"{start} is after {end}")
    url = f"{INDEX_URL}?fromDate={start.strftime(DATE_FORMAT)}&toDate={end.strftime(DATE_FORMAT)}"
    payload = transport.get_json(url)
    if not isinstance(payload, dict):
        raise CircularsError(f"{url}: the response is not an object (shape change?)")
    echoed_start = _day(payload.get("fromDate"), DATE_FORMAT, "the echoed fromDate")
    echoed_end = _day(payload.get("toDate"), DATE_FORMAT, "the echoed toDate")
    if (echoed_start, echoed_end) != (start, end):
        raise CircularsError(
            f"asked for {start}..{end} but the endpoint echoed {echoed_start}..{echoed_end}. "
            "It answers 200 and substitutes its default window when a parameter name is wrong, "
            "so this result is not a search of the range asked for. Refusing it."
        )
    entries = payload.get("data")
    if not isinstance(entries, list):
        raise CircularsError(f"{url}: 'data' is not a list (shape change?)")
    rows = [_row(e) for e in entries if isinstance(e, dict)]
    if outside := [r for r in rows if not start <= r.day <= end]:
        raise CircularsError(
            f"{len(outside)} of {len(rows)} rows fall outside {start}..{end}, "
            f"e.g. {outside[0].display_no} on {outside[0].day}"
        )
    return rows


def _windows(start: date, end: date, days: int) -> Iterator[tuple[date, date]]:
    at = start
    while at <= end:
        stop = min(at + timedelta(days=days - 1), end)
        yield at, stop
        at = stop + timedelta(days=1)


def search(
    transport: Any,
    start: date,
    end: date,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> list[Circular]:
    """Every circular between `start` and `end`, walked in windows.

    A window that comes back at `WINDOW_ROW_LIMIT` rows or more is split in half and re-read,
    because the response carries no total and a truncated window would silently drop a rate
    boundary. A single day still at the limit raises: better to stop than to return a list that
    quietly misses a circular.
    """
    found: dict[str, Circular] = {}
    pending = list(_windows(start, end, window_days))
    while pending:
        window_start, window_end = pending.pop(0)
        rows = index(transport, window_start, window_end)
        if len(rows) >= WINDOW_ROW_LIMIT:
            if window_start == window_end:
                raise CircularsError(
                    f"{window_start} alone returns {len(rows)} rows, at or above the "
                    f"{WINDOW_ROW_LIMIT}-row limit, so it may be truncated and cannot be split "
                    "further. Stopping rather than returning a possibly incomplete list."
                )
            middle = window_start + (window_end - window_start) // 2
            pending.insert(0, (window_start, middle))
            pending.insert(1, (middle + timedelta(days=1), window_end))
            continue
        for row in rows:
            found.setdefault(row.display_no or f"{row.department}{row.number}", row)
    return sorted(found.values(), key=lambda c: (c.day, c.display_no))


def cost_candidates(circulars: Sequence[Circular]) -> list[Circular]:
    """Circulars whose subject announces a charge change and does not name a segment we do not
    trade. Not filtered by department: see `NON_CASH_SUBJECT` for why that would have dropped the
    most relevant circular in the archive."""
    return [c for c in circulars if c.matches_cost and c.is_cash_equity]


def audit_window(transport: Any, start: date, end: date) -> dict[str, Any]:
    """Read a window whole, then as two halves, and report any disagreement. Three requests.

    This is the completeness check the response itself cannot give us: it carries no total, so a
    truncated window is indistinguishable from a quiet one. If the halves find a circular the
    whole window missed, every result from a window that size is suspect.
    """
    middle = start + (end - start) // 2
    whole = {c.display_no for c in index(transport, start, end)}
    first = {c.display_no for c in index(transport, start, middle)}
    second = {c.display_no for c in index(transport, middle + timedelta(days=1), end)}
    halves = first | second
    return {
        "window": f"{start}..{end}",
        "rows_whole": len(whole),
        "rows_in_halves": len(halves),
        "missing_from_whole": sorted(halves - whole),
        "only_in_whole": sorted(whole - halves),
        "agrees": halves == whole,
    }


def candidate_report(
    candidates: Sequence[Circular],
    *,
    per_year: dict[int, tuple[int, int]],
    audit: dict[str, Any] | None,
    today: date,
) -> str:
    """The evidence note: what was searched, what came back, and what a human must still read.

    Written so the owner can approve or reject each candidate without re-running anything, which
    is the sign-off P0-16 requires before a block is written to the cost table.
    """
    searched = sorted(per_year)
    lines = [
        f"# NSE cost-rate circulars: candidate list ({today.isoformat()})",
        "",
        "Found by searching NSE's circular index (ADR 0017, 4 requests a minute). **Nothing here",
        "has been read yet.** `date` is the circular's own date, which is typically weeks before",
        "the rate takes effect — the effective date is in the PDF body and must be read from",
        "there (P0-16's acceptance criteria).",
        "",
        "## What was searched",
        "",
        f"- Years: {searched[0]}-{searched[-1]}" if searched else "- Years: none",
        "- One request per year; the index returns a whole year in one response (no row cap",
        "  observed up to 6,788 rows).",
        "- Kept: subjects naming a charge, levy, duty or fee. Dropped: subjects naming a segment",
        "  we do not trade (F&O, currency, commodity, EGR, WDM/debt, SLB, mutual fund, SME).",
        "  Not filtered by department — that would have dropped NSE/faac/6665.",
        "",
    ]
    if audit is not None:
        verdict = "agree" if audit.get("agrees") else "**DISAGREE — results are suspect**"
        lines += [
            "## Completeness audit",
            "",
            f"Window {audit.get('window')} read whole ({audit.get('rows_whole')} rows) and as two",
            f"halves ({audit.get('rows_in_halves')} rows): the two {verdict}.",
            "",
        ]
        if missing := audit.get("missing_from_whole"):
            lines += [f"Missing from the whole window: {missing}", ""]
    lines += ["## Rows per year", "", "| Year | Circulars | Candidates |", "| --- | --- | --- |"]
    lines += [f"| {y} | {per_year[y][0]} | {per_year[y][1]} |" for y in searched]
    lines += [
        "",
        f"## Candidates ({len(candidates)})",
        "",
        "| Circular | Date | Dept | Subject | PDF |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in candidates:
        row = item.as_row()
        lines.append(
            f"| {row['circular']} | {row['date']} | {row['department']} | "
            f"{row['subject']} | [{item.file_name}]({row['url']}) |"
        )
    lines += [
        "",
        "## What the owner has to decide",
        "",
        "Tick the circulars that genuinely set a **cash-equity** rate. A candidate here is only a",
        "subject-line match; some will turn out to be F&O, a clarification, or a circular that was",
        "later deferred or withdrawn. No block goes into `config/costs.yaml` until the list is",
        "approved, and each block needs its segment, unit, verbatim sentence and the PDF's hash.",
        "",
    ]
    return "\n".join(lines)


def download(transport: Any, circular: Circular, data_dir: Path) -> Path:
    """Fetch one circular's PDF into the NSE cache (skipped if we already hold it)."""
    if not circular.url:
        raise CircularsError(f"{circular.display_no}: no file link")
    try:
        return fetch(transport, circular.url, data_dir, name=circular.file_name or None)
    except NseBlockedError as error:
        raise CircularsError(f"{circular.display_no}: {error}") from error
