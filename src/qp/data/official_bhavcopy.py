"""Fetch the official NSE bhavcopy for a session and the one before it (P0-22, ADR 0020).

SmartAPI's candle for a day can hold the last traded price where NSE's official close differs, for
about 4 stocks in 250 a day. The bhavcopy is the record (ADR 0013), so the daily run now brings it
in itself: one or two small files a night, through `qp.data.nse_web` (4 requests a minute, one at a
time, 60 a run), imported with the same `update_day` the owner's hand downloads use.

What this step never does:
- fail the run because NSE is unreachable, slow, has not published yet, or refused us: the broker's
  prices still serve the day and the next run tries again (a refusal is the exception: see below);
- retry after a refusal. A 401, 403, 429 or 451 is recorded under `state/` and nothing more is sent
  by any step until the owner runs `qp data nse-clear` (ADR 0017 clause 6, ADR 0021). Nothing
  expires the block by itself. While it is in force the step still succeeds, and says so in the
  run's result and alert, as the news step does.

What it does fail on: a file that downloads but cannot be read, or that disagrees with a stored
day. That is a data problem, not a network one.
"""

import http.client
import logging
import shutil
import urllib.error
import zipfile
import zlib
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final

import polars as pl

from qp.data import nse_web
from qp.data.bhavcopy import BhavcopyError
from qp.data.calendar import IST
from qp.data.nse_files import NOTE_LENGTH, fetch_all
from qp.data.smartapi import FINAL_AFTER
from qp.data.store import has_day
from qp.data.update import INBOX, find_in_inbox, update_day

log = logging.getLogger("qp.daily")

Outcome = str  # "held", "imported", "not_published", "blocked" or "unavailable"
NAME: Final = "BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"


def _download(
    data_dir: Path, day: date, transport: Callable[[], Any], now: Callable[[], datetime]
) -> Outcome | None:
    """Put `day`'s file in the inbox. Returns why there is none, or None when it is there."""
    if reason := nse_web.block_reason(data_dir, now()):
        log.warning("official bhavcopy %s not asked: NSE refused us earlier (%s)", day, reason)
        return "blocked"
    moment = now()
    if day == moment.date() and moment.time() < FINAL_AFTER:
        return "not_published"  # same rule as SmartAPI: a close is final only after 18:00 IST
    try:
        result = fetch_all(transport(), [NAME.format(day=day)], data_dir, data_dir / INBOX)
    except nse_web.NseBlockedError as error:
        log.warning("official bhavcopy %s: NSE refused us, nothing more is sent: %s", day, error)
        if warning := nse_web.remember_refusal(data_dir, error, now()):
            raise nse_web.NseRecordError(f"{warning} Refusal: {error}") from error
        return "blocked"
    except (
        urllib.error.URLError,  # includes HTTP errors other than the 404 handled by fetch_all
        http.client.HTTPException,  # a connection dropped part-way through the body
        OSError,
        TimeoutError,
        nse_web.NseBudgetError,
        nse_web.NseMovedError,
        nse_web.NseConcurrencyError,
    ) as error:
        log.warning("official bhavcopy %s unavailable (%s: %s)", day, type(error).__name__, error)
        return "unavailable"
    if result.left:
        log.warning("official bhavcopy %s not asked: this run's NSE budget is spent", day)
    elif result.not_found:
        log.info("official bhavcopy %s is not published yet", day)
    return "unavailable" if result.left else ("not_published" if result.not_found else None)


def ensure_official(
    data_dir: Path,
    day: date,
    *,
    transport: Callable[[], Any],
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> Outcome:
    """Make sure `day` is stored from its official file. Costs no request if it already is."""
    if has_day(data_dir, day):
        return "held"
    name = NAME.format(day=day)
    # A file is ours (and may be set aside if unreadable) when we downloaded it, even if the run
    # died before importing it. A file the owner dropped in by hand is never set aside.
    waiting = find_in_inbox(data_dir, day)
    ours = waiting is None or _same_file(waiting, nse_web.cached(data_dir, name))
    if waiting is None and (missing := _download(data_dir, day, transport, now)):
        return missing
    try:
        update_day(data_dir, day)  # a conflict with a stored day, or a disk fault, raises: loud
    except UNREADABLE as error:  # only the ways a damaged download fails to parse
        if not ours:
            raise
        _set_aside(data_dir, day, now())
        log.warning(
            "official bhavcopy %s was unreadable (%s: %s); set aside, asked again",
            day, type(error).__name__, error,
        )  # fmt: skip
        return "unavailable"
    if not has_day(data_dir, day):
        raise RuntimeError(f"official bhavcopy {day} was imported but is not stored")
    return "imported"


UNREADABLE: Final = (
    zipfile.BadZipFile,
    BhavcopyError,
    zlib.error,
    EOFError,
    ValueError,  # includes UnicodeDecodeError
    pl.exceptions.PolarsError,
)


def _same_file(inbox_copy: Path, cached: Path | None) -> bool:
    """True when the inbox file is our own download: the cached file, or the part of it that was
    copied before a run died. An owner's own file is not a prefix of ours."""
    if cached is None:
        return False
    return cached.read_bytes().startswith(inbox_copy.read_bytes())


def _set_aside(data_dir: Path, day: date, when: datetime) -> None:
    """Move a corrupt download (inbox copy and cached copy) out of the way so the next run asks
    again, instead of finding the bad cached copy and failing every night until it is deleted."""
    folder = nse_web.raw_dir(data_dir) / "bad"
    folder.mkdir(parents=True, exist_ok=True)
    name = NAME.format(day=day)
    for source in (data_dir / INBOX / name, nse_web.raw_dir(data_dir) / name):
        if source.is_file():
            shutil.move(source, folder / f"{when:%Y%m%dT%H%M%S}-{source.parent.name}-{name}")


def step(
    data_dir: Path,
    *,
    previous_session: Callable[[date], date],
    transport: Callable[[], Any] = nse_web.nse_transport,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> Callable[[date], str | None]:
    """The daily-run step: the session before `session`, then `session` itself. Returns a note
    for the run's result when NSE has refused us, else None."""

    def official_bhavcopy(session: date) -> str | None:
        for day in (previous_session(session), session):
            outcome = ensure_official(data_dir, day, transport=transport, now=now)
            log.info("official bhavcopy %s: %s", day, outcome)
            if outcome == "blocked":
                reason = nse_web.block_reason(data_dir, now())
                return f"blocked, `qp data nse-clear` to retry ({reason})"[:NOTE_LENGTH]
            if outcome == "unavailable":
                break  # nothing more is asked of NSE this run, the network may be down
        return None

    return official_bhavcopy


def recheck(
    data_dir: Path,
    sessions: Sequence[date],
    *,
    transport: Callable[[], Any] = nse_web.nse_transport,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> str | None:
    """Ask again for every one of `sessions` still without its official file, newest first, and
    name those still missing. A day already held costs no request. A refusal stops it for good
    (ADR 0021): no retry goes round one."""
    missing: list[date] = []
    broken: list[str] = []
    waiting = sorted(sessions, reverse=True)
    for index, day in enumerate(waiting):
        try:
            outcome = ensure_official(data_dir, day, transport=transport, now=now)
        except nse_web.NseRecordError:
            raise
        except Exception as error:  # one bad file must not stop the older days being asked
            log.warning("official bhavcopy %s failed: %s", day, error)
            broken.append(f"{day} ({type(error).__name__})")
            continue
        if outcome == "blocked":
            reason = nse_web.block_reason(data_dir, now())
            return f"official closes: blocked, `qp data nse-clear` to retry ({reason})"[
                :NOTE_LENGTH
            ]
        if outcome == "unavailable":  # nothing more is asked this run: the network may be down
            missing += [d for d in waiting[index:] if not has_day(data_dir, d)]
            break
        today = day == now().date() and now().time() < FINAL_AFTER
        if outcome == "not_published" and not today:
            missing.append(day)
    if not missing and not broken:
        return None
    named = ", ".join([str(d) for d in sorted(missing)] + sorted(broken))
    return f"closing prices not yet checked against the official file: {named}; will retry"
