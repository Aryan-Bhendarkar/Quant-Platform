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

import json
import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from qp.data.nse_web import NseBlockedError, fetch, is_nse, record_response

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
    r"futures\s+and\s+options|\bf\s*&\s*o\b|\bfno\b|derivative|\boptions?\b|\bfutures?\b"
    r"|currency|commodit|electronic\s+gold|\begr\b|interest\s+rate"
    r"|\bwdm\b|wholesale\s+debt|debt\s+(?:segment|market)|corporate\s+bond|\bslb\b"
    r"|securities\s+lending|mutual\s+fund|\bmfss\b|\bsme\b|offer\s+for\s+sale"
    r"|negotiated\s+trade|tri[-\s]?party\s+repo|annual\s+subscription"
    r"|global\s+indices|india\s+vix|\bnvix\b",
    re.IGNORECASE,
)

# Desks that only ever set charges for something we do not trade. A denylist, not an allowlist:
# an unrecognised department is kept, so a circular can never be dropped for coming from a desk
# we have not seen before. (An allowlist would have dropped NSE/faac/6665 - see above.)
NON_CASH_DEPARTMENTS: Final = frozenset(
    {
        "wdtr",  # wholesale debt market trading
        "faop",  # futures and options
        "cd",  # currency derivatives
        "cdtr",
        "com",  # commodities
        "comtr",
        "nmf",  # mutual fund service system
    }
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
    def identity(self) -> str:
        """What makes two rows the same circular. The display number, not the URL: NSE sometimes
        returns the same circular with a `null` link, and the same number never pointed at two
        different files in any sample taken."""
        return self.display_no or f"{self.department}/{self.number}"

    @property
    def matches_cost(self) -> bool:
        """The subject announces a charge change."""
        return bool(COST_SUBJECT.search(self.subject))

    @property
    def is_cash_equity(self) -> bool:
        """The subject does not name a segment we do not trade, and the desk is not one that only
        serves such a segment. A subject naming no segment at all counts as in scope: the PDF has
        to be read to find out, and reading one PDF too many is cheaper than missing a boundary."""
        if self.department in NON_CASH_DEPARTMENTS:
            return False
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


NULL_LINK = re.compile(r"null\d*\.null$|/null$", re.IGNORECASE)


# Keys every index row has. A row without one is a shape change: reading a missing subject or desk
# as empty would drop a circular from the candidates without a word. A `fileDept` that is there
# but null is real NSE data and reads as an empty desk, which `cost_candidates` keeps.
ROW_KEYS: Final = ("cirDate", "sub", "fileDept", "circFilelink", "circFilename")


def _require_row(entry: object) -> dict[str, Any]:
    if (
        not isinstance(entry, dict)
        or any(key not in entry for key in ROW_KEYS)
        or not isinstance(entry["sub"], str)
        or not (entry.get("circDisplayNo") or entry.get("circNumber"))
    ):
        raise CircularsError(f"unexpected row shape, refusing the response: {str(entry)[:200]!r}")
    return entry


def _row(entry: dict[str, Any]) -> Circular:
    """One index row. A row whose link NSE filled in with the string "null" keeps its identity
    but loses its link: the circular exists, the PDF just cannot be addressed from this row.

    Measured 2026-12-13: circulars 75950 and 77812 each came back twice in the same search, once
    as NMF75950.zip / CML77812.pdf and once as null75950.null / null77812.null. Keying on the URL
    would count one circular as two and then try to download a URL that cannot resolve."""
    url = str(entry.get("circFilelink") or "")
    file_name = str(entry.get("circFilename") or "")
    if NULL_LINK.search(url) or file_name.lower() in {"", "null"}:
        url, file_name = "", ""
    elif not url.startswith("https://") or not is_nse(url):
        raise CircularsError(f"circular {entry.get('circNumber')!r}: link is not an NSE URL: {url}")
    return Circular(
        number=str(entry.get("circNumber") or ""),
        display_no=str(entry.get("circDisplayNo") or ""),
        day=_day(entry.get("cirDate"), ROW_DATE_FORMAT, "cirDate"),
        department=str(entry.get("fileDept") or "").lower(),
        category=str(entry.get("circCategory") or ""),
        subject=str(entry.get("sub") or ""),
        file_name=file_name,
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
    rows = [_row(_require_row(e)) for e in entries]
    if outside := [r for r in rows if not start <= r.day <= end]:
        raise CircularsError(
            f"{len(outside)} of {len(rows)} rows fall outside {start}..{end}, "
            f"e.g. {outside[0].display_no} on {outside[0].day}"
        )
    return rows


OVERLAP_DAYS: Final = 3
DEFAULT_PASSES: Final = 2
# How many circulars may differ between a whole window and its two halves before the read
# is treated as truncated rather than merely flaky. Measured 2026-12-13: exactly one
# circular (NSE/CML/72481) came and went between reads of the same range, in both
# directions on different attempts, out of ~5,821. A handful of flapping rows is a reason
# to read twice and union; a large gap means the response was cut and nothing it returned
# can be trusted.
AUDIT_TOLERANCE: Final = 5


def _windows(
    start: date, end: date, days: int, overlap: int = OVERLAP_DAYS
) -> Iterator[tuple[date, date]]:
    """Consecutive windows that overlap by `overlap` days, so a circular sitting at a boundary
    cannot fall between two reads. Duplicates are removed by the caller."""
    at = start
    while at <= end:
        stop = min(at + timedelta(days=days - 1), end)
        yield at, stop
        if stop >= end:
            return
        at = max(start, stop + timedelta(days=1) - timedelta(days=overlap))


def search(
    transport: Any,
    start: date,
    end: date,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    passes: int = DEFAULT_PASSES,
) -> list[Circular]:
    """Every circular between `start` and `end`, read in overlapping windows and unioned.

    Deduplicated on the PDF URL, which is the circular's real identity. The index emits exact
    duplicate rows — measured 2026-12-13, 2026 Q1 returned 1,644 rows for 1,441 distinct
    circulars, and every repeated display number pointed at the same URL, so nothing is lost.

    `passes` reads the whole range more than once and unions the results, because **one read can
    silently omit a circular**: NSE/CML/72481 (late January 2026) came back in a full-year read
    and not in the half-year read that covered January. There is no way to detect that from a
    single response, so the only defence is to look twice. Windows also overlap by
    `OVERLAP_DAYS`, so a circular at a boundary cannot fall between two reads.

    A window at or above `WINDOW_ROW_LIMIT` rows is split and re-read in case NSE ever starts
    capping a response; a single day still at the limit raises rather than returning a list that
    might be short.
    """
    if passes < 1:
        raise CircularsError(f"passes={passes}: the range has to be read at least once")
    found: dict[str, Circular] = {}
    for _ in range(passes):
        pending = list(_windows(start, end, window_days))
        while pending:
            window_start, window_end = pending.pop(0)
            rows = index(transport, window_start, window_end)
            if len(rows) >= WINDOW_ROW_LIMIT:
                if window_start == window_end:
                    raise CircularsError(
                        f"{window_start} alone returns {len(rows)} rows, at or above the "
                        f"{WINDOW_ROW_LIMIT}-row limit, so it may be truncated and cannot be "
                        "split further. Stopping rather than returning a possibly short list."
                    )
                middle = window_start + (window_end - window_start) // 2
                pending.insert(0, (window_start, middle))
                pending.insert(1, (middle + timedelta(days=1), window_end))
                continue
            for row in rows:
                seen = found.get(row.identity)
                if seen is None or (not seen.url and row.url):
                    found[row.identity] = row  # prefer the variant that has a usable link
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
    whole_rows = index(transport, start, end)
    first = index(transport, start, middle)
    second = index(transport, middle + timedelta(days=1), end)
    whole = {c.identity for c in whole_rows}
    halves = {c.identity for c in first} | {c.identity for c in second}
    missing = sorted(halves - whole)
    extra = sorted(whole - halves)
    return {
        "window": f"{start}..{end}",
        # raw rows and distinct circulars are different numbers: the index emits exact duplicates
        "raw_rows_whole": len(whole_rows),
        "circulars_whole": len(whole),
        "raw_rows_in_halves": len(first) + len(second),
        "circulars_in_halves": len(halves),
        "missing_from_whole": missing,
        "only_in_whole": extra,
        "discrepancy": len(missing) + len(extra),
        "agrees": not missing and not extra,
        "truncated": len(missing) > AUDIT_TOLERANCE,
    }


# --- P0-18: proving the windows were complete ---------------------------------------------------

# The index gives no total, so a window is proven by three things: it echoes the range asked for,
# it is under `WINDOW_ROW_LIMIT` rows, and a second cut of the same year (two halves) finds what
# the whole-year search recorded.
CACHE_SUBDIR: Final = Path("raw") / "nse" / "circular_index"
_NOTE_DATE: Final = re.compile(r"candidate list \((\d{4}-\d{2}-\d{2})\)")
_NOTE_YEAR: Final = re.compile(r"^\| (\d{4}) \| (\d+) \| (\d+) \|", re.MULTILINE)
_NOTE_CIRCULAR: Final = re.compile(r"^\| (\S+/\S+) \| (\d{4})-\d{2}-\d{2} \|", re.MULTILINE)


@dataclass(frozen=True)
class WindowProof:
    start: date
    end: date
    echoed_from: str
    echoed_to: str
    raw_rows: int
    circulars: list[Circular]


class _Cached:
    """Keeps each index response on disk, so a window is asked for once (ADR 0017 clause 4). The
    response is stored before it is checked: a refused answer stays refused, and is evidence."""

    def __init__(self, transport: Any, data_dir: Path, file: Path) -> None:
        self.transport = transport
        self.data_dir = data_dir
        self.file = file
        self.payload: Any = None

    def get_json(self, url: str) -> Any:
        if self.file.is_file():
            self.payload = json.loads(self.file.read_text(encoding="utf-8"))
        else:
            self.payload = self.transport.get_json(url)
            self.file.parent.mkdir(parents=True, exist_ok=True)
            partial = self.file.with_name(self.file.name + ".part")
            partial.write_text(json.dumps(self.payload), encoding="utf-8")
            os.replace(partial, self.file)
            record_response(self.data_dir, self.file, url)
        return self.payload


def cached_window(data_dir: Path, start: date, end: date) -> Path:
    return data_dir / CACHE_SUBDIR / f"{start:%Y%m%d}_{end:%Y%m%d}.json"


def prove_window(transport: Any, data_dir: Path, start: date, end: date) -> WindowProof:
    """`index()` for one window, from the cache if we hold it, with the evidence it rests on."""
    file = cached_window(data_dir, start, end)
    source = _Cached(transport, data_dir, file)
    try:
        rows = index(source, start, end)
        if len(rows) >= WINDOW_ROW_LIMIT:
            raise CircularsError(f"{start}..{end}: {len(rows)} rows, it may be truncated; split it")
    except (CircularsError, ValueError) as error:
        if not file.is_file():
            raise
        raise CircularsError(
            f"{error} [cached response {file}: it is replayed instead of asking again; "
            "move it aside to ask again]"
        ) from error
    found: dict[str, Circular] = {}
    for row in rows:
        if row.identity not in found or not found[row.identity].url:
            found[row.identity] = row
    return WindowProof(
        start=start,
        end=end,
        echoed_from=source.payload["fromDate"],
        echoed_to=source.payload["toDate"],
        raw_rows=len(rows),
        circulars=list(found.values()),
    )


def half_years(first_year: int, last: date) -> list[tuple[date, date]]:
    """Jan-Jun and Jul-Dec of each year up to `last`: every day once."""
    halves = [
        half
        for year in range(first_year, last.year + 1)
        for half in (
            (date(year, 1, 1), date(year, 6, 30)),
            (date(year, 7, 1), date(year, 12, 31)),
        )
    ]
    return [(start, min(end, last)) for start, end in halves if start <= last]


def proof_report(proofs: Sequence[WindowProof], *, note: str) -> str:
    """The half-year reads against the candidate note of the P0-16 search: per window the echoed
    range and row count, per year the distinct circulars, and every candidate on one side only."""
    dated = _NOTE_DATE.search(note)
    recorded = {int(y): (int(n), int(c)) for y, n, c in _NOTE_YEAR.findall(note)}
    if dated is None or not recorded:
        raise CircularsError("the candidate note has no search date or per-year table")
    searched_on = date.fromisoformat(dated.group(1))
    found = {c.identity: c for proof in proofs for c in proof.circulars}
    years = sorted({p.start.year for p in proofs})
    listed = {no for no, year in _NOTE_CIRCULAR.findall(note) if int(year) in years}
    candidates = {c.identity: c for c in cost_candidates(list(found.values()))}

    lines = [
        "## Windows",
        "",
        "| Window asked | Echoed | Rows | Distinct |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {p.start:{DATE_FORMAT}}..{p.end:{DATE_FORMAT}} | {p.echoed_from}..{p.echoed_to} "
        f"| {p.raw_rows} | {len(p.circulars)} |"
        for p in proofs
    ]
    lines += [
        "",
        f"## Years, up to the search date {searched_on.isoformat()}",
        "",
        "| Year | P0-16 whole-year distinct | Halves distinct | Difference "
        "| Candidates not listed | Verdict |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for year in years:
        then = [c for c in found.values() if c.day.year == year and c.day <= searched_on]
        new = [c for c in then if c.identity in candidates and c.identity not in listed]
        before = recorded.get(year, (0, 0))[0]
        difference = len(then) - before
        spans = [p for p in proofs if p.start.year == year]
        complete = (
            before > 0 and abs(difference) <= AUDIT_TOLERANCE and all(p.circulars for p in spans)
        )
        lines.append(
            f"| {year} | {before} | {len(then)} | {difference} | {len(new)} "
            f"| {'complete' if complete else 'NOT PROVEN'} |"
        )
    late = sorted(
        (c for key, c in candidates.items() if key not in listed), key=lambda c: (c.day, c.identity)
    )
    gone = sorted(listed - candidates.keys())
    lines += ["", "## Late circulars: none" if not late else "## Late circulars", ""]
    lines += [f"- {c.identity} ({c.day.isoformat()}): {c.as_row()['subject']}" for c in late]
    lines += ["", f"Listed in the note but not in these reads: {', '.join(gone) or 'none'}.", ""]
    return "\n".join(lines)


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
        f"- Each year read {DEFAULT_PASSES}x and unioned, in windows overlapping by",
        f"  {OVERLAP_DAYS} days. The index returns a whole year in one response (no row cap seen",
        "  up to 6,788 rows), but one read can omit a circular, so once is not enough.",
        "- Kept: subjects naming a charge, levy, duty or fee, from any desk. Dropped: subjects",
        "  naming a segment we do not trade (F&O, futures, options, currency, commodity, EGR,",
        "  WDM/debt, SLB, mutual fund, SME), and desks that only",
        "  ever serve such a segment (wdtr, faop, cd, com, nmf).",
        "- **Not** filtered by an allowlist of departments: that would have dropped",
        "  NSE/faac/6665, the most relevant circular in the archive. The department filter is a",
        "  denylist, so an unrecognised desk is kept.",
        "",
    ]
    if audit is not None:
        if audit.get("truncated"):
            verdict = "**the window was TRUNCATED — nothing it returned can be trusted**"
        elif audit.get("discrepancy"):
            verdict = (
                "they differ by "
                f"{audit['discrepancy']}, which is why each year is read more than once"
            )
        else:
            verdict = "they agree"
        lines += [
            "## Completeness audit",
            "",
            f"Window {audit.get('window')} read whole ({audit.get('circulars_whole')} distinct "
            f"circulars from {audit.get('raw_rows_whole')} rows) and as two halves "
            f"({audit.get('circulars_in_halves')} from {audit.get('raw_rows_in_halves')}): "
            f"{verdict}.",
            "",
            "Distinct circulars and raw rows are different numbers on purpose: the index emits",
            "exact duplicate rows, and sometimes the same circular twice with the file name",
            '"null" in one of them.',
            "",
        ]
        if missing := audit.get("missing_from_whole"):
            lines += [
                f"Seen in a half-window but not in the whole one: {missing}. **So this list "
                "cannot be certified complete from this endpoint alone** — reading twice makes a "
                "miss unlikely, not impossible.",
                "",
            ]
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
