"""Fetch a short, named list of files from NSE's archives (ADR 0017).

One file at a time through `qp.data.nse_web`: paced, cached, budgeted. A file already held costs
no request, so running the same list again picks up where the last run stopped.

Also the nightly surveillance file, REG_IND<ddmmyy>.csv, and the risk flags built from it (P1-11).
Its URL is the one NSE's own "All Reports" listing gives for "Surveillance Indicator"
(`/api/daily-reports?key=CM`, read 2026-12-22). For the session and the one before it:

- A file not published yet (404) or a network fault never fails the run; the next run asks again.
  The date of each miss is kept (`risk_flags.MISSES`), and replaced by the day the file is first
  fetched, so a late file is usable only from the session after we got it.
- A refusal (401, 403, 429, 451, or a page where the CSV should be) is recorded and stops every NSE
  request until the owner runs `qp data nse-clear` (ADR 0017 clause 6, ADR 0021).
- A damaged file (cut off, far too few rows, or one the parser cannot read) is not stored, and
  counts as a miss like a 404. A damaged copy already in the NSE cache is moved to `bad/` there
  and asked for again; it is not an answer from NSE, so never a refusal.
- No other fault here (calendar, damaged held file or record, disk) fails the daily run: the old
  tables are kept and go stale. Only a refusal that cannot be recorded does.
"""

import csv
import http.client
import io
import json
import logging
import os
import re
import shutil
import urllib.error
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Final

import polars as pl

from qp.data import nse_web, risk_flags
from qp.data.calendar import IST, CalendarError
from qp.data.nse_web import ThrottledTransport, fetch, is_nse

log = logging.getLogger("qp.daily")

ARCHIVE: Final = "https://nsearchives.nseindia.in/content"
OLD_BHAVCOPY: Final = re.compile(r"cm\d{2}([A-Z]{3})(\d{4})bhav\.csv\.zip")
UDIFF_BHAVCOPY: Final = re.compile(r"BhavCopy_NSE_CM_0_0_0_\d{8}_F_0000\.csv\.zip")


def url_for(entry: str) -> str:
    """A full NSE URL as it is, or the archive URL of a bhavcopy file name."""
    if entry.startswith("https://"):
        if not is_nse(entry):
            raise ValueError(f"not an NSE URL: {entry}")
        return entry
    if match := OLD_BHAVCOPY.fullmatch(entry):
        month, year = match.groups()
        return f"{ARCHIVE}/historical/EQUITIES/{year}/{month}/{entry}"
    if UDIFF_BHAVCOPY.fullmatch(entry):
        return f"{ARCHIVE}/cm/{entry}"
    raise ValueError(f"neither an NSE URL nor a bhavcopy file name: {entry!r}")


@dataclass
class Result:
    saved: list[Path] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)  # not tried: this run's budget was spent


def fetch_all(
    transport: ThrottledTransport, entries: Sequence[str], data_dir: Path, target: Path
) -> Result:
    """Copy each entry into `target`. A 404 is recorded and skipped; a refusal propagates and
    stops the whole list (ADR 0017 clause 6)."""
    urls = [url_for(entry) for entry in entries]  # reject a bad list before any request
    target.mkdir(parents=True, exist_ok=True)
    result = Result()
    for position, url in enumerate(urls):
        name = url.rsplit("/", 1)[-1]
        held = nse_web.cached(data_dir, name)
        if held is None and nse_web.requests_left() == 0:
            result.left = list(entries[position:])
            break
        try:
            held = held or fetch(transport, url, data_dir)
        except urllib.error.HTTPError as error:
            if error.code != 404:  # noqa: PLR2004
                raise
            result.not_found.append(url)
            continue
        result.saved.append(Path(shutil.copy2(held, target / name)))
    return result


RegIndOutcome = str  # "held", "saved", "not_published", "blocked", "unavailable" or "rejected"
REG_IND_NAME: Final = "REG_IND{day:%d%m%y}.csv"
PUBLISHED_AFTER: Final = time(18, 0)  # as for the closes: today's file is not asked for before
MIN_SECURITIES: Final = 3000  # the file lists every NSE security, about 3,600
REQUIRED_COLUMNS: Final = frozenset({"symbol", "status", "series", "gsm"})


def check_reg_ind(path: Path) -> None:
    """Raise unless `path` is a whole REG_IND file that the parser reads. A body that is not this
    CSV at all is a refusal (ADR 0017: treat a change of shape as one); a damaged one, or one
    the parser would not read, is only rejected."""
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    try:
        rows = [row for row in csv.reader(io.StringIO(text)) if row]
    except csv.Error as error:
        raise risk_flags.RiskFlagError(f"not readable as CSV: {error}") from error
    header = {name.strip().lower() for name in rows[0]} if rows else set()
    if not header >= REQUIRED_COLUMNS:
        raise nse_web.NseBlockedError(
            "the body is not a REG_IND file (no Symbol, Status, Series, GSM header)"
        )
    if any(len(row) != len(rows[0]) for row in rows):
        raise risk_flags.RiskFlagError("a row has the wrong number of fields (cut off?)")
    if len(rows) - 1 < MIN_SECURITIES:
        raise risk_flags.RiskFlagError(f"only {len(rows) - 1} securities (cut off?)")
    risk_flags.read_cells(path)  # never store what `build` could not read


def _record_miss(data_dir: Path, name: str, day: date) -> None:
    misses = risk_flags.read_misses(data_dir)
    misses[name] = max(day, misses.get(name, day))
    target = data_dir / risk_flags.REG_IND_DIR / risk_flags.MISSES
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(
        json.dumps({k: v.isoformat() for k, v in sorted(misses.items())}, indent=1),
        encoding="utf-8",
    )
    os.replace(partial, target)


def _set_aside(data_dir: Path, copy: Path, when: datetime) -> None:
    """Move a damaged cached copy out of the way, so the next run asks again."""
    folder = nse_web.raw_dir(data_dir) / "bad"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.move(copy, folder / f"{when:%Y%m%dT%H%M%S}-{copy.parent.name}-{copy.name}")


def ensure_reg_ind(  # noqa: PLR0911 (one return per outcome)
    data_dir: Path,
    day: date,
    *,
    transport: Callable[[], Any],
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> RegIndOutcome:
    """Make sure `day`'s file is under `raw/surveillance/reg_ind`."""
    name = REG_IND_NAME.format(day=day)
    target = data_dir / risk_flags.REG_IND_DIR / name
    if target.is_file():
        return "held"
    moment = now()
    if reason := nse_web.block_reason(data_dir, moment):
        log.warning("%s not asked: NSE refused us earlier (%s)", name, reason)
        return "blocked"
    if day == moment.date() and moment.time() < PUBLISHED_AFTER:
        return "not_published"
    try:
        if (copy := nse_web.cached(data_dir, name)) is not None:  # left by another command
            try:
                check_reg_ind(copy)
            except (nse_web.NseBlockedError, risk_flags.RiskFlagError) as error:
                log.warning("%s: the cached copy is damaged, set aside: %s", name, error)
                _set_aside(data_dir, copy, moment)
                _record_miss(data_dir, name, moment.date())
                return "rejected"
        cached = nse_web.fetch(
            transport(), f"{ARCHIVE}/cm/{name}", data_dir, now=moment, check=check_reg_ind
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        if name in risk_flags.read_misses(data_dir):  # late: dated from today, recorded first
            _record_miss(data_dir, name, moment.date())
        partial = target.with_name(target.name + ".part")
        shutil.copyfile(cached, partial)
        os.replace(partial, target)
    except nse_web.NseBlockedError as error:
        log.warning("%s: NSE refused us, nothing more is sent: %s", name, error)
        if warning := nse_web.remember_refusal(data_dir, error, moment):
            raise nse_web.NseRecordError(f"{warning} Refusal: {error}") from error
        return "blocked"
    except risk_flags.RiskFlagError as error:
        log.warning("%s rejected, not stored: %s", name, error)
        _record_miss(data_dir, name, moment.date())  # no usable file yet, as for a 404
        return "rejected"
    except urllib.error.HTTPError as error:
        if error.code != 404:  # noqa: PLR2004
            log.warning("%s unavailable (HTTP %s)", name, error.code)
            return "unavailable"
        _record_miss(data_dir, name, moment.date())
        return "not_published"
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        nse_web.NseBudgetError,
        nse_web.NseMovedError,
        nse_web.NseConcurrencyError,
    ) as error:
        log.warning("%s unavailable (%s: %s)", name, type(error).__name__, error)
        return "unavailable"
    return "saved"


def reg_ind_step(
    data_dir: Path,
    *,
    previous_session: Callable[[date], date],
    next_session: Callable[[date], date],
    transport: Callable[[], Any] = nse_web.nse_transport,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> Callable[[date], None]:
    """The daily-run step: fetch the files, then rebuild the flags from every file held."""

    def risk_flags_step(session: date) -> None:
        # nothing here may end the session: the old tables stay, and go stale if this persists.
        # `NseRecordError` is deliberately not caught.
        try:
            for day in (previous_session(session), session):
                outcome = ensure_reg_ind(data_dir, day, transport=transport, now=now)
                log.info("REG_IND %s: %s", day, outcome)
                if outcome in ("blocked", "unavailable"):
                    break
            risk_flags.save(risk_flags.build(data_dir, next_session=next_session), data_dir)
        except (
            risk_flags.FlagsUnavailable,
            risk_flags.RiskFlagError,
            CalendarError,
            OSError,
            pl.exceptions.PolarsError,
        ) as error:
            log.warning("risk flags not updated (%s: %s)", type(error).__name__, error)

    return risk_flags_step
