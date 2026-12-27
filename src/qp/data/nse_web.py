"""The only permitted route to NSE and NSE Indices websites (ADR 0017).

ADR 0017 allows automated requests to NSE's own sites at a polite rate: at most
`MAX_REQUESTS_PER_MINUTE` requests, one at a time, never concurrently, at most
`MAX_REQUESTS_PER_RUN` in one command run, with every file cached so it is never fetched twice.
This module is where that rate lives. No other module may call `urllib`, `httpx` or a browser
tool against an NSE host, and `tests/test_nse_web.py` checks that.

Use it through `nse_transport()` and `fetch()`:

    transport = nse_transport()                       # paced, budgeted, honest User-Agent
    index = transport.get_json(CIRCULAR_INDEX)        # waits its turn
    path = fetch(transport, url, data_dir)            # cached; no request if we hold the file

Three things are deliberate, because each was a way the limit could have been defeated:

- **The pacing state is process-wide, not per object.** ADR 0017's budget is per *command run*.
  A per-instance counter would have let two loops in two functions hit NSE at full speed while
  each believed it was inside the budget, and `nse_transport()` returns a cached singleton for
  the same reason.
- **The clock and sleep are module-private.** They are a test seam, not constructor arguments:
  a public `sleep=` would have let any caller disable the limiter in one line while still
  "going through nse_web".
- **A refusal is a stop, including an HTTP 200 refusal.** NSE serves its interstitial and
  "resource not found" pages as HTML with status 200, so a body that is too small, or that does
  not start with the magic bytes its extension promises, or HTML served for a text file, or JSON
  that does not decode, does not parse or only says "denied", raises `NseBlockedError` as well.
  Redirects are refused outright rather than followed, because a followed redirect leaves the
  host check behind.

`NseBlockedError` must not be caught and retried. A block is not transient: stop the run, write
it under "Blocked" in `docs/HANDOFF.md`, and let the owner fetch the file by hand.
"""

import contextlib
import csv
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, ClassVar, Final
from urllib.parse import urlsplit

from filelock import FileLock, Timeout

from qp.data.third_party import Transport, UrllibTransport

log = logging.getLogger("qp.data.nse_web")

# ADR 0017 clause 2. A change to these needs a new ADR, not an argument at a call site.
MAX_REQUESTS_PER_MINUTE: Final = 4
MIN_INTERVAL_SECONDS: Final = 60.0 / MAX_REQUESTS_PER_MINUTE
MAX_REQUESTS_PER_RUN: Final = 60

# ADR 0017 clause 1. Both TLDs are real: the circular index is served from www.nseindia.com and
# its PDFs from nsearchives.nseindia.com, while the index's own `circFilelink` values point at
# nsearchives.nseindia.in. Anything outside this set is refused by `_NseUrllibTransport`, so an
# NSE host we have not listed fails loudly instead of being fetched unpaced.
NSE_DOMAINS: Final = frozenset({"nseindia.com", "nseindia.in", "niftyindices.com"})

# NSE's official MCP server is a different service under the same domain, with its own documented
# limit of <= 1 call per second (ADR 0017 leaves it unchanged; `qp.data.nse_mcp` implements it).
# Pacing it at 4 requests a minute would break it, so it is not an ADR 0017 host.
MCP_HOST: Final = "mcp.nseindia.in"

# ADR 0017 clause 6.
BLOCKED_STATUSES: Final = frozenset({401, 403, 429, 451})
# NSE's block and "resource not found" pages are small HTML documents served with status 200.
# The smallest real file seen so far is a 176 KB circular PDF.
MIN_BODY_BYTES: Final = 2048
MAGIC_BYTES: Final = {".pdf": b"%PDF", ".zip": b"PK\x03\x04", ".xlsx": b"PK\x03\x04"}
# urllib raises these as plain HTTP errors when it cannot build a target (no Location header, or
# an odd scheme), so `_NoRedirects` never sees them. We asked for a file and were sent nowhere.
REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})
STOP_STATUSES: Final = BLOCKED_STATUSES | REDIRECT_STATUSES
# Text files have no magic bytes, so for these a body that opens with an HTML tag is the block page.
# A short allowlist on purpose: some .xls files are HTML tables, and an .html page may be wanted.
TEXT_SUFFIXES: Final = frozenset({".csv", ".txt", ".dat", ".json"})
HTML_START: Final = re.compile(
    rb"(?:\xef\xbb\xbf)?\s*<(?:!--|(?:!doctype\s+html|html|head|body|script)\b)", re.IGNORECASE
)
# The one way a real CSV opens with "<": a header such as "<TICKER>,<DATE>". Any other "<", or a
# "{", at the start of a .csv is some page or error message, HTML or not.
ANGLE_HEADER: Final = re.compile(rb"<\w+>\s*,")
# A denial served as JSON with status 200: an error field that says so, in an object with no rows.
DENIAL_KEYS: Final = frozenset({"message", "msg", "error", "detail", "reason", "title"})
DENIAL_TEXT: Final = re.compile(
    r"\b(?:(?:access|request|permission)\s+(?:is\s+|was\s+|has\s+been\s+)?(?:denied|blocked)"
    r"|forbidden|unauthori[sz]ed|too\s+many\s+requests|rate\s+limit|captcha)\b",
    re.IGNORECASE,
)

RAW_SUBDIR: Final = "nse"
# A cached file name is often NSE's own `circFilename`: remote, untrusted, and used as a
# path. Allowlist its shape rather than hunting for separators (a check for "/" alone
# misses "..\\x.pdf" and "C:x.pdf" on Windows, where the cache lives).
# Must also END in an alphanumeric, underscore or dash: Windows silently strips a trailing
# dot or space, so "manifest_nse.csv." would resolve to the manifest and slip past the
# reserved-name check below.
SAFE_FILE_NAME: Final = re.compile(
    r"(?!\.{1,2}$)[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9_-])?"
)
# Windows resolves these to devices whatever the extension, so "NUL.pdf" is not a file.
WINDOWS_DEVICES: Final = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{n}" for n in range(1, 10)),
        *(f"lpt{n}" for n in range(1, 10)),
    }
)
MANIFEST_NAME: Final = "manifest_nse.csv"
MANIFEST_COLUMNS: Final = ["path", "url", "bytes", "sha256", "retrieved_at"]


def _user_agent() -> str:
    """ADR 0017 clause 5: one stable, honest identity, carrying our real version."""
    try:
        installed = version("qp")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree
        installed = "0"
    return f"qp-data/{installed} (personal research; low rate)"


USER_AGENT: Final = _user_agent()


class NseBlockedError(Exception):
    """NSE refused the request. Do not retry, back off or change headers: stop and tell the owner.

    Raised for HTTP 401, 403, 429 and 451, for a redirect (except `NseMovedError`), and
    for a status-200 body that is not what was asked for (ADR 0017 clause 6). Callers may add
    context, but must never treat it as transient.
    """

    def __init__(self, message: str = "", *, host: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.host = host
        self.status = status


class NseNotSentError(NseBlockedError):
    """We sent nothing because an earlier refusal is in force. It carries no new information."""


class NseRecordError(Exception):
    """A refusal could not be written anywhere, so the next run would not know about it.
    Deliberately not an `OSError`: no caller's network or disk handling may swallow it."""


class NseBudgetError(Exception):
    """This run has already made `MAX_REQUESTS_PER_RUN` NSE requests; nothing further was sent."""


class NseMovedError(Exception):
    """NSE redirected us to another NSE host: the resource moved, we are not blocked.

    Still not followed — following a redirect leaves the host check behind — but the response is
    different from a block: update the URL constant to the new location and run again, rather than
    stopping and telling the owner. NSE began moving `www.nseindia.com` to `www.nseindia.in` with
    HTTP 301 during December 2026, which is how this case was found.
    """


class NseConcurrencyError(Exception):
    """Two NSE requests overlapped. ADR 0017 clause 2 allows exactly one at a time."""


# --- process-wide pacing state -----------------------------------------------------------------
# Module level on purpose: the budget in ADR 0017 is per command run, not per object.

_guard = threading.Lock()
_last_request: float | None = None
_requests_made = 0
_budget = MAX_REQUESTS_PER_RUN

# Test seam. Private: a public `sleep=` argument would be a one-line way to disable the limiter.
_monotonic: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


# The last request's wall-clock time is also kept on disk, with a lock, so that back-to-back or
# overlapping commands share one pace and one slot (the in-process state above cannot see them).
_wall: Callable[[], float] = time.time


def _state_dir() -> Path:
    # per user, not the shared temp folder, where another account could plant the files
    folder = Path.home() / ".qp" / "nse-throttle"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _wait_for_other_processes(stamp: Path) -> None:
    try:
        last = float(stamp.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return
    last = min(last, _wall())  # a clock set backwards must not stall us for hours
    while (waited := _wall() - last) < MIN_INTERVAL_SECONDS:
        _sleep(MIN_INTERVAL_SECONDS - waited)


def requests_made() -> int:
    return _requests_made


def requests_left() -> int:
    return _budget - _requests_made


def reset_run_budget(limit: int = MAX_REQUESTS_PER_RUN) -> None:
    """Start a new command run's budget. `limit` may only be lowered, never raised past the ADR."""
    global _last_request, _requests_made, _budget  # noqa: PLW0603 (per-run, process-wide)
    if not 1 <= limit <= MAX_REQUESTS_PER_RUN:
        raise ValueError(
            f"limit={limit} is outside 1..{MAX_REQUESTS_PER_RUN} NSE requests per run "
            "(ADR 0017 clause 2); raising it needs a new ADR"
        )
    _last_request = None
    _requests_made = 0
    _budget = limit


def is_nse(url: str) -> bool:
    """True for an NSE or NSE Indices *website* host, including subdomains; False for the MCP
    server, which has its own limit. Matches on the host only, so a lookalike such as
    `nseindia.com.example.net` does not match."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host == MCP_HOST or host.endswith(f".{MCP_HOST}"):
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in NSE_DOMAINS)


# A refusal is remembered on disk so the next scheduled run (a new process) does not ask again
# (ADR 0017 clause 6, P0-19, ADR 0021). The record is `state/nse_refusal.json`: host, status, time
# and run id, written atomically. It blocks every NSE caller until the owner runs
# `qp data nse-clear`; nothing expires it, because a refusal is a stop and the scheduler must never
# retry (CLAUDE.md, ADR 0017). An unreadable record counts as blocked, never as clear.
# `nse_blocked.txt` is the older one-line flag the news and bhavcopy steps used; it is
# still written alongside, and a flag found alone still blocks.
BLOCK_FLAG: Final = "nse_blocked.txt"
REFUSAL_STATE: Final = Path("state") / "nse_refusal.json"
_RUN_ID: Final = uuid.uuid4().hex  # one id per process, i.e. per command run
_REPLACE_ATTEMPTS: Final = 5
_REPLACE_PAUSE_SECONDS: Final = 0.05

# The same refusal, held in this process. It is set before anything is written to disk, so a write
# that fails cannot let a later step, or a transport with no data folder, send again. Only
# `clear_block` ends it.
_refused: str | None = None


def _latch(reason: str) -> None:
    global _refused  # noqa: PLW0603 (process-wide, on purpose)
    _refused = reason


def forget_refusal_in_memory() -> None:
    """Drop the in-process latch, as a new process would. The record on disk is untouched.
    For `clear_block` and tests only."""
    global _refused  # noqa: PLW0603
    _refused = None


def _refusal_file(data_dir: Path) -> Path:
    return data_dir / REFUSAL_STATE


def block_reason(data_dir: Path, now: datetime | None = None) -> str | None:
    """Why NSE is blocked for this data folder, or None if it was never refused or the owner
    cleared it. `now` is accepted for callers' clocks but never matters: a block does not expire.
    Fails safe: a record that cannot be read or understood is a block, and so is a refusal this
    process has seen, whether or not it reached the disk."""
    del now
    if reason := _reason_on_disk(data_dir):
        return reason
    if _refused is None:
        return None
    return f"NSE refused us earlier in this run ({_refused}); nothing more is sent"


def _reason_on_disk(data_dir: Path) -> str | None:
    unreadable = (
        "{} is unreadable, so NSE is treated as blocked (run `qp data nse-clear` after checking it)"
    )
    state = _refusal_file(data_dir)
    try:
        if state.exists():
            record = json.loads(state.read_text(encoding="utf-8"))
            refused_at = datetime.fromisoformat(record["refused_at"])
            host, status, run_id = record["host"], record["status"], record["run_id"]
            return (
                f"NSE refused us (host {host}, HTTP {status}, run {run_id}) at "
                f"{refused_at.isoformat()}; no request is sent until the owner runs "
                "`qp data nse-clear`"
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return unreadable.format(REFUSAL_STATE.as_posix())
    flag = data_dir / BLOCK_FLAG
    try:
        if not flag.exists():
            return None
        return flag.read_text(encoding="utf-8", errors="replace").strip() or "NSE refused earlier"
    except OSError:
        return unreadable.format(BLOCK_FLAG)


def require_not_blocked(data_dir: Path, now: datetime | None = None) -> None:
    """Raise `NseBlockedError` before any request is made if a refusal is still in force."""
    if reason := block_reason(data_dir, now):
        raise NseNotSentError(f"Blocked: {reason}. Nothing was sent (ADR 0017 clause 6).")


def write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        partial.write_text(text, encoding="utf-8")
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(partial, target)
                return
            except PermissionError:  # Windows: a scanner or reader holds the file for a moment
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                _sleep(_REPLACE_PAUSE_SECONDS)
    finally:
        partial.unlink(missing_ok=True)


def record_block(
    data_dir: Path,
    reason: str,
    when: str,
    *,
    error: NseBlockedError | None = None,
    run_id: str | None = None,
) -> None:
    """Remember a refusal so no later run sends another request until the owner clears it.

    The in-process latch is set first. If the state file cannot be written the one-line flag, which
    blocks on its own, is written directly. Raises `NseRecordError` if neither reaches the disk.
    Callers handling a refusal use `remember_refusal`, which never raises."""
    _latch(reason)
    record = {
        "host": error.host if error else "",
        "status": error.status if error else None,
        "refused_at": when,
        "run_id": run_id or _RUN_ID,
        "reason": reason,
    }
    flag, line = data_dir / BLOCK_FLAG, f"{when} {reason}\n"
    stored = False
    try:
        write_atomic(_refusal_file(data_dir), json.dumps(record, indent=2) + "\n")
        stored = True
    except OSError as problem:
        log.error("could not write %s: %s", REFUSAL_STATE.as_posix(), problem)
    try:
        write_atomic(flag, line)
        return
    except OSError as problem:
        log.error("could not write %s: %s", BLOCK_FLAG, problem)
    if stored:
        return
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        flag.write_text(line, encoding="utf-8")  # plain write: the rename may be what fails
    except OSError as problem:
        raise NseRecordError(
            f"the NSE refusal was NOT recorded under {data_dir} ({problem}). The next run will "
            "not know about it: stop the scheduled task and fix the data folder before any run."
        ) from problem


def remember_refusal(
    data_dir: Path, error: NseBlockedError, when: datetime | None = None
) -> str | None:
    """The one way to record a refusal while handling it: it never raises, so nothing can replace
    the refusal. Returns None when it is on disk, else a warning the caller must show.
    A "nothing was sent" error never replaces the record of the refusal that caused it."""
    if isinstance(error, NseNotSentError) and _reason_on_disk(data_dir):
        return None
    try:
        record_block(data_dir, str(error), (when or datetime.now(UTC)).isoformat(), error=error)
    except NseRecordError as problem:
        log.critical("%s", problem)
        return str(problem)
    return None


def remove_record(path: Path) -> None:
    """Delete a record whatever state it is in: read-only, or a folder where a file should be."""
    if path.is_dir():
        shutil.rmtree(path)
        return
    try:
        path.unlink()
    except PermissionError:  # read-only on Windows
        path.chmod(stat.S_IWRITE | stat.S_IREAD)
        path.unlink()


def clear_block(data_dir: Path) -> bool:
    """The owner's way out (`qp data nse-clear`). True if there was anything to clear."""
    found = False
    for path in (_refusal_file(data_dir), data_dir / BLOCK_FLAG):
        if path.exists():
            remove_record(path)
            found = True
    forget_refusal_in_memory()
    return found


def raw_dir(data_dir: Path) -> Path:
    """Where NSE downloads are cached (ADR 0017 clause 4)."""
    return data_dir / "raw" / RAW_SUBDIR


# --- the throttle ------------------------------------------------------------------------------


def _require_clear() -> None:
    """Stop every NSE request after a refusal, even from a caller that forgot to ask: the latch,
    and the record under `QP_DATA_DIR`; callers keep their own earlier check (ADR 0021)."""
    if folder := os.environ.get("QP_DATA_DIR"):
        require_not_blocked(Path(folder))
    elif _refused is not None:
        raise NseNotSentError(
            f"Blocked: NSE refused us earlier in this run ({_refused}). Nothing was sent "
            "(ADR 0017 clause 6)."
        )


@contextlib.contextmanager
def _remembering_refusals() -> Iterator[None]:
    """The transport records a refusal itself, so no caller can forget to."""
    try:
        yield
    except NseBlockedError as error:
        _latch(str(error))
        if folder := os.environ.get("QP_DATA_DIR"):
            remember_refusal(Path(folder), error)  # logs critically if it cannot be written
        else:
            log.error("QP_DATA_DIR is not set: the NSE refusal is held for this run only")
        raise


class _Turn:
    """Holds the single NSE slot for the length of one request: paces it, counts it against the
    run budget, and raises rather than queueing if another request is already in flight."""

    def __init__(self, url: str) -> None:
        self.url = url

    def __enter__(self) -> "_Turn":
        global _last_request, _requests_made  # noqa: PLW0603 (per-run, process-wide)
        if not _guard.acquire(blocking=False):
            raise NseConcurrencyError(
                f"another NSE request is already in flight; {self.url} was not sent. ADR 0017 "
                "clause 2 allows one at a time: do the requests in sequence, not in threads."
            )
        self._process_lock = FileLock(_state_dir() / "lock", timeout=0)
        try:
            self._process_lock.acquire()
        except Timeout as error:
            _guard.release()
            raise NseConcurrencyError(
                f"another command is making an NSE request; {self.url} was not sent"
            ) from error
        try:
            if _requests_made >= _budget:
                raise NseBudgetError(
                    f"{_budget} NSE requests already made in this run; stopping before "
                    f"{self.url} (ADR 0017 clause 2). Split the work across runs."
                )
            while _last_request is not None:
                waited = _monotonic() - _last_request
                if waited >= MIN_INTERVAL_SECONDS:
                    break
                _sleep(MIN_INTERVAL_SECONDS - waited)
            if _last_request is None:  # first request of this process
                _wait_for_other_processes(_state_dir() / "last_request")
            _require_clear()  # again: a refusal may have arrived while we waited
            _last_request = _monotonic()
            _requests_made += 1
            partial = _state_dir() / f"last_request.{os.getpid()}"
            partial.write_text(repr(_wall()), encoding="ascii")
            os.replace(partial, _state_dir() / "last_request")
        except BaseException:
            self._process_lock.release()
            _guard.release()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self._process_lock.release()
        _guard.release()


def _blocked(url: str, why: str, status: int | None = None) -> NseBlockedError:
    return NseBlockedError(
        f"NSE refused {url}: {why}. Stop: do not retry, back off or change headers (ADR 0017 "
        "clause 6). Write it under 'Blocked' in docs/HANDOFF.md and let the owner fetch the file "
        "by hand.",
        host=(urlsplit(url).hostname or "").lower(),
        status=status,
    )


def _check_body(url: str, destination: Path, size: int) -> None:
    """A status-200 block page is still a block. NSE serves its interstitial and not-found pages
    as small HTML documents with status 200, so size and magic bytes decide, not the status."""
    if size < MIN_BODY_BYTES:
        raise _blocked(url, f"the body is {size} bytes, below {MIN_BODY_BYTES} (a block page?)")
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        with destination.open("rb") as handle:
            head = handle.read(MIN_BODY_BYTES)
        if HTML_START.match(head):
            raise _blocked(url, f"the body is an HTML page, not a {suffix} file (a block page?)")
        text = head.removeprefix(b"\xef\xbb\xbf").lstrip()
        if suffix == ".csv" and text.startswith((b"<", b"{")) and not ANGLE_HEADER.match(text):
            raise _blocked(url, "the body is a page or an error message, not a CSV file")
    expected = MAGIC_BYTES.get(suffix)
    if expected is None:
        return
    with destination.open("rb") as handle:
        start = handle.read(len(expected))
    if start != expected:
        raise _blocked(url, f"the body does not begin with {expected!r} (HTML instead of a file?)")


def _check_payload(url: str, payload: Any) -> None:
    """Refuse a JSON denial such as {"message": "Access Denied"}. Only an object that carries no
    rows or nested data can be one, so an answer with content is never refused."""
    if not isinstance(payload, dict) or any(
        isinstance(value, dict | list) and value for value in payload.values()
    ):
        return
    for key, value in payload.items():
        if key.lower() in DENIAL_KEYS and isinstance(value, str) and DENIAL_TEXT.search(value):
            raise _blocked(url, f"the body is a JSON denial ({value[:100]!r})")


class ThrottledTransport:
    """A `Transport` that paces NSE requests against process-wide state.

    Non-NSE hosts pass straight through, unpaced and uncounted, so the same wrapper can sit in
    front of a transport that also talks to GitHub or Hugging Face. Use `nse_transport()` rather
    than building one: its inner transport refuses any URL that is not an NSE host, which is what
    keeps an unlisted NSE domain or a bare IP from being fetched unpaced.
    """

    def __init__(self, inner: Transport) -> None:
        self._inner = inner

    def get_json(self, url: str) -> Any:
        if not is_nse(url):
            return self._inner.get_json(url)
        _require_clear()
        with _Turn(url), _remembering_refusals():
            try:
                payload = self._inner.get_json(url)
            except urllib.error.HTTPError as error:
                if error.code in STOP_STATUSES:
                    raise _blocked(url, f"HTTP {error.code} {error.reason}", error.code) from error
                raise
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise _blocked(url, "the body is not JSON (a block page?)") from error
            _check_payload(url, payload)
            return payload

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        if not is_nse(url):
            return self._inner.download(url, destination)
        _require_clear()
        with _Turn(url), _remembering_refusals():
            try:
                digest, size = self._inner.download(url, destination)
            except urllib.error.HTTPError as error:
                if error.code in STOP_STATUSES:
                    raise _blocked(url, f"HTTP {error.code} {error.reason}", error.code) from error
                raise
            _check_body(url, destination, size)
            return digest, size


# --- the transport -----------------------------------------------------------------------------


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed. Following one leaves the host check behind: an NSE URL can
    redirect to a captcha host (so a block would arrive as a 200 from somewhere else), and urllib
    would follow an https -> http downgrade.

    Not following it still leaves two very different situations to tell apart. A redirect to
    another NSE host over HTTPS means the resource moved and the fix is to update a URL constant
    (`NseMovedError`). Anything else — a different site, or a downgrade to http — is treated as a
    block (`NseBlockedError`), because that is what an interstitial or a CDN challenge looks like.
    """

    def redirect_request(  # noqa: PLR0917 (urllib's signature)
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        if newurl.startswith("https://") and is_nse(newurl):
            raise NseMovedError(
                f"NSE answered {req.full_url} with HTTP {code} to {newurl}. The resource moved to "
                "another NSE host; we are not blocked. We do not follow redirects (that would "
                "leave the host check behind), so point the caller at the new URL and run again."
            )
        why = f"HTTP {code} redirect to {newurl}, which we do not follow"
        raise _blocked(req.full_url, why, code)


class _NseUrllibTransport(UrllibTransport):
    """`UrllibTransport` with ADR 0017's honest identity, no redirects, and NSE hosts only."""

    headers: ClassVar[dict[str, str]] = {"User-Agent": USER_AGENT}
    opener: ClassVar[urllib.request.OpenerDirector | None] = urllib.request.build_opener(
        _NoRedirects()
    )

    def _request(self, url: str) -> urllib.request.Request:
        if not is_nse(url):
            raise NseBlockedError(
                f"{url} is not an NSE website host. This transport only talks to "
                f"{sorted(NSE_DOMAINS)}; use a plain UrllibTransport for anything else."
            )
        return super()._request(url)


_shared: ThrottledTransport | None = None


def nse_transport() -> ThrottledTransport:
    """The one transport every NSE caller uses. A singleton, so the pacing and the run budget
    cannot be reset by building another one."""
    global _shared  # noqa: PLW0603 (one transport per process, on purpose)
    if _shared is None:
        _shared = ThrottledTransport(_NseUrllibTransport())
    return _shared


# --- caching (ADR 0017 clause 4) ---------------------------------------------------------------


def _cache_target(folder: Path, name: str, url: str) -> Path:
    """Where `name` is allowed to land inside the cache.

    `name` is usually NSE's own `circFilename`, i.e. a value from a remote JSON document, so it is
    untrusted input on a path. `..\\..\\x.pdf`, `C:x.pdf` and a bare `\\` all slip past a check for
    `/` on Windows, which is where the cache lives. An allowlisted shape is the only thing worth
    trusting here, with a containment check behind it.
    """
    if not name:
        raise ValueError(f"cannot work out a file name from {url!r}; pass name=")
    if not SAFE_FILE_NAME.fullmatch(name):
        raise ValueError(
            f"refusing {name!r} as a file name for {url!r}: a cached name may only hold letters, "
            "digits, dot, dash and underscore, and may not be '.' or '..'"
        )
    # A remote name must not be able to take over a file the cache keeps for itself: the audit
    # manifest, or an in-flight ".part". Windows compares names case-insensitively, so so do we.
    lowered = name.lower()
    if lowered.split(".", 1)[0] in WINDOWS_DEVICES:
        raise ValueError(f"refusing {name!r} for {url!r}: Windows resolves that to a device")
    if lowered == MANIFEST_NAME.lower() or lowered.endswith(".part"):
        raise ValueError(
            f"refusing {name!r} for {url!r}: the cache keeps that name for its own use"
        )
    target = folder / name
    if target.parent.resolve() != folder.resolve():  # belt and braces behind the pattern
        raise ValueError(f"refusing {name!r}: it would land outside {folder}")
    return target


def manifest_path(data_dir: Path) -> Path:
    return raw_dir(data_dir) / MANIFEST_NAME


def cached(data_dir: Path, name: str) -> Path | None:
    """The cached file, if we already hold it. No request is made to find out."""
    target = raw_dir(data_dir) / name
    return target if target.is_file() else None


def _record(  # noqa: PLR0917 (a manifest row; keyword-only at the one call site)
    data_dir: Path, name: str, url: str, digest: str, size: int, when: datetime
) -> None:
    file = manifest_path(data_dir)
    fresh = not file.exists()
    with file.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_COLUMNS)
        if fresh:
            writer.writeheader()
        writer.writerow(
            {
                "path": name,
                "url": url,
                "bytes": size,
                "sha256": digest,
                "retrieved_at": when.astimezone(UTC).isoformat(),
            }
        )


def record_response(data_dir: Path, file: Path, url: str) -> None:
    """A manifest row for an index response kept under `raw_dir` (ADR 0017 clause 4). The hash
    is of the stored JSON, not of the bytes NSE sent."""
    body = file.read_bytes()
    name = file.relative_to(raw_dir(data_dir)).as_posix()
    when = datetime.fromtimestamp(file.stat().st_mtime, UTC)
    _record(data_dir, name, url, hashlib.sha256(body).hexdigest(), len(body), when)


def fetch(
    transport: Transport,
    url: str,
    data_dir: Path,
    *,
    name: str | None = None,
    now: datetime | None = None,
    check: Callable[[Path], None] | None = None,
) -> Path:
    """Download `url` into the NSE cache and return the file, or return it without a request if
    we already hold it (ADR 0017 clause 4). Every download appends a manifest row, so a run is
    auditable afterwards: which file, from which URL, which hash, when. `check` sees a new
    download before it is kept; if it raises, nothing is stored."""
    name = name or Path(urlsplit(url).path).name
    folder = raw_dir(data_dir)
    target = _cache_target(folder, name, url)
    if target.is_file():
        return target
    folder.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    try:
        digest, size = transport.download(url, partial)
        if check is not None:
            check(partial)
    except BaseException:
        with contextlib.suppress(OSError):  # a locked .part must not replace a refusal
            partial.unlink(missing_ok=True)
        raise
    on_disk = hashlib.sha256(partial.read_bytes()).hexdigest()
    if on_disk != digest:
        partial.unlink(missing_ok=True)
        raise NseBlockedError(f"{url}: the file on disk does not match the hash of what we read")
    os.replace(partial, target)
    _record(data_dir, name, url, digest, size, now or datetime.now(UTC))
    return target
