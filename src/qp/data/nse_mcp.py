"""Client for NSE's official bhavcopy MCP server (read-only, no login), and the nightly check of
stored closes against it (docs/research/nse-mcp-evaluation.md, ADR 0014).

Rules: at most one call per second; only listed read tools (never `force_gc`); answers about a
past date are cached under `QP_DATA_DIR/cache/nse_mcp/`; symbols are not unique across series,
so history is filtered to `EQ` and a bulk-quote mismatch is re-checked on `EQ` history.

A 401, 403, 429 or 451, a redirect, a web page or captcha, or an error worded as a denial is a
stop (ADR 0023): it is not retried, and nothing more is sent, in this run or a later one, until the
owner runs `qp data nse-mcp-clear`.

A night on which the bulk quotes had already moved past the session is only partly verified: not a
pass and, on its own, not a failure (ADR 0024). `close_verification` says which stored closes may
be trusted.
"""

import hashlib
import http.client
import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

import polars as pl

from qp.data import nse_web
from qp.data.bhavcopy import SOURCE as OFFICIAL_SOURCE
from qp.data.calendar import IST
from qp.data.smartapi import read_broker_prices
from qp.data.store import scan_prices
from qp.validation import guard

URL = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
TOOLS = frozenset(
    {
        "get_stock_history",
        "get_bulk_quote",
        "get_corporate_actions",
        "get_index_history",
        "get_index_valuation",
        "get_market_breadth",
        "get_market_mood",
        "get_cache_status",
    }
)  # read tools we use; anything else (e.g. force_gc) is refused
MIN_INTERVAL = 1.1  # seconds between calls
RETRY_WAITS = (2.0, 5.0)  # seconds before each retry of a failed call
TIMEOUT_SECONDS = 30
MAX_HISTORY_MONTHS = 3
MAX_INDEX_MONTHS = 12
MAX_BULK = 50
MAX_RECHECKS = 30  # EQ-history re-checks per run (1.1 s each)
MAX_UNVERIFIED_SHARE = 0.1  # above this, the check is incomplete
CLOSE_TOLERANCE = 0.01  # rupees
PASSING = frozenset({"ok", "sampled"})  # check statuses that count as a pass
MIN_HELD_SHARE = 0.9  # a partly verified night needs closes for this share of the daily symbols
VOLUME_TOLERANCE = 1  # shares
REDIRECTS = range(300, 400)  # never followed; a stop (ADR 0023)
MAX_ERROR_BODY = 65_536  # bytes of an error status's body that are read
USER_AGENT = "qp/0.1 (personal research)"
log = logging.getLogger("qp.data.nse_mcp")

Transport = Callable[[str, dict[str, Any]], Any]


class NseMcpError(Exception):
    """An NSE MCP call failed or answered with an error."""


class NseMcpBlockedError(NseMcpError):
    """The server refused us, now or earlier: do not retry. A handler of `NseMcpError` that
    carries on must let this one through, or the refusal would pass for one missing answer."""


# A refusal is remembered as ADR 0021 does it for the websites, in a record of its own (ADR 0023):
# `state/nse_mcp_refusal.json` plus a one-line flag, either of which blocks. It does not expire.
BLOCK_FLAG: Final = "nse_mcp_blocked.txt"
REFUSAL_STATE: Final = Path("state") / "nse_mcp_refusal.json"

# The same refusal held in this process, set before anything is written to disk.
_refused: str | None = None

# Rate-limit and status wording that `nse_web.DENIAL_TEXT` does not cover. A status number counts
# only after "HTTP", "status" or "error code": a bare "code 451" can be a scrip or company code.
# "blocked" counts only when said of us: a scrip can be blocked for trading.
_LIMIT_TEXT: Final = re.compile(
    r"\brate[\s_-]*limit|\bthrottled\b|\btoo[\s_-]*many[\s_-]*requests\b|\bquota\s+exceeded\b"
    r"|\b(?:http(?:/\d(?:\.\d)?)?(?:\s+(?:status|error))?|status|error(?=\s+code))"
    r"(?:\s+code)?[\s:=]*(?:401|403|429|451)\b"
    r"|\b(?:you|your\s+(?:ip(?:\s+address)?|access|request|client))\s+"
    r"(?:have\s+been|has\s+been|are|is)\s+blocked\b",
    re.IGNORECASE,
)
# Keys (lower case) whose value can be a refusing status, as a number or a string.
_STATUS_KEYS: Final = frozenset(
    {"code", "status", "statuscode", "status_code", "httpstatus", "http_status"}
)
_REFUSING: Final = frozenset(str(status) for status in nse_web.BLOCKED_STATUSES)


def _words(value: Any) -> str:
    """`str(value)`, or nothing for a value nested too deeply to print."""
    try:
        return str(value)
    except RecursionError:
        return ""


def _says_no(text: str) -> bool:
    return bool(nse_web.DENIAL_TEXT.search(text) or _LIMIT_TEXT.search(text))


def _is_page(text: str) -> bool:
    """The server only ever sends JSON, so markup is an interstitial or a block page."""
    return text.lstrip("\ufeff \t\r\n").startswith("<")


def _refusing_status(holder: Mapping[str, Any]) -> str | None:
    """The `key value` in `holder` that is a refusing status, or None."""
    for key, value in holder.items():
        if str(key).lower() in _STATUS_KEYS and _words(value) in _REFUSING:
            return f"{key} {value}"
    return None


def _denied_one(error: Any, beside: Mapping[str, Any]) -> str | None:
    """One error that is a refusal: by being a refusing status, by its words, or by a status in
    it, in its `data` or beside it."""
    said, holders = _words(error), [beside]
    if said in _REFUSING:
        return f"error {said}"
    if isinstance(error, dict):
        keys = nse_web.DENIAL_KEYS | {"data", "type"}
        said = " ".join(_words(v) for k, v in error.items() if k.lower() in keys)
        holders.append(error)
        if isinstance(data := error.get("data"), dict):
            holders.append(data)
    for holder in holders:
        if status := _refusing_status(holder):
            return f"{status}: {said}"
    return said if _says_no(said) else None


def _denied_errors(value: Mapping[str, Any]) -> str | None:
    """A refusal under `error`, or in the `errors` list."""
    if (error := value.get("error")) and (refusal := _denied_one(error, value)):
        return refusal
    errors = value.get("errors")
    for item in errors if isinstance(errors, list) else [errors]:
        if item is not None and (refusal := _denied_one(item, {})):
            return refusal
    return None


def _denied_object(value: Any) -> str | None:
    """A JSON denial. `error` and `errors` are always checked. A message or title counts, as in
    `nse_web`, only in an object with no rows or nested data."""
    if not isinstance(value, dict):
        return None
    if refusal := _denied_errors(value):
        return refusal
    if any(isinstance(v, list | dict) and v for v in value.values()):
        return None
    for key, said in value.items():
        if key.lower() in nse_web.DENIAL_KEYS and isinstance(said, str) and _says_no(said):
            return said
    return None


def _denied_result(result: Mapping[str, Any]) -> str | None:
    """A tool result, failed or not, that is a refusal. A status with no `error` beside it counts
    only in a failed one: rows of an answer can hold the same numbers."""
    content = result.get("content")
    text = "".join(
        str(c.get("text", ""))
        for c in (content if isinstance(content, list) else [])
        if isinstance(c, dict) and c.get("type") == "text"
    )
    if _is_page(text) or (result.get("isError") and _says_no(text)):
        return text
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return text if _says_no(text) else None
    if result.get("isError") and isinstance(payload, dict) and (s := _refusing_status(payload)):
        return s
    return _denied_object(payload)


def _denial(reply: Any) -> str | None:
    """The words in which an answer refuses us, or None. An ordinary error such as "no data" is
    not a refusal."""
    if isinstance(reply, str):  # a body that is not JSON
        return reply if _is_page(reply) or _says_no(reply) else None
    if not isinstance(reply, dict):
        return None
    result = reply.get("result")
    if reply.get("error"):
        return _denied_errors(reply)
    if isinstance(result, dict):
        return _denied_errors(reply) or _denied_result(result)
    return _refusing_status(reply) or _denied_object(reply)  # no result: a failed answer


def _error_body_denies(error: urllib.error.HTTPError) -> bool:
    """True when the body of an error status is worded as a denial or captcha. Markup alone is
    not one here: a gateway serves its 502 and 503 pages as HTML."""
    try:
        text = error.read(MAX_ERROR_BODY).decode("utf-8", errors="replace")
    except (OSError, ValueError, AttributeError, KeyError, http.client.HTTPException):
        return False  # no body to read
    if _says_no(text):
        return True
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return False
    return isinstance(parsed, dict) and _denial(parsed) is not None


def forget_refusal_in_memory() -> None:
    """Drop the in-process latch, as a new process would. For `clear_block` and tests only."""
    global _refused  # noqa: PLW0603 (process-wide, on purpose)
    _refused = None


def block_reason(data_dir: Path | None) -> str | None:
    """Why the MCP server is blocked, or None. Fails safe: a record that cannot be read or
    understood is a block, and so is a refusal this process has seen."""
    if data_dir is not None and (reason := _reason_on_disk(data_dir)):
        return reason
    if _refused is None:
        return None
    return f"NSE MCP refused us earlier in this run ({_refused}); nothing more is sent"


def _reason_on_disk(data_dir: Path) -> str | None:
    unreadable = (
        "{} is unreadable, so NSE MCP is treated as blocked "
        "(run `qp data nse-mcp-clear` after checking it)"
    )
    state = data_dir / REFUSAL_STATE
    try:
        if state.exists():
            record = json.loads(state.read_text(encoding="utf-8"))
            refused_at = datetime.fromisoformat(record["refused_at"])
            status = record["status"]
            how = f"HTTP {status}" if status else "in an answer"
            return (
                f"NSE MCP refused us ({how}) at {refused_at.isoformat()}; no "
                "request is sent until the owner runs `qp data nse-mcp-clear`"
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return unreadable.format(REFUSAL_STATE.as_posix())
    flag = data_dir / BLOCK_FLAG
    try:
        if not flag.exists():
            return None
        return flag.read_text(encoding="utf-8", errors="replace").strip() or "NSE MCP refused us"
    except OSError:
        return unreadable.format(BLOCK_FLAG)


def record_block(data_dir: Path, reason: str, status: int | None) -> None:
    """Write the refusal to disk. Raises `NseRecordError` if neither file can be written."""
    when = datetime.now(UTC).isoformat()
    record = {"host": nse_web.MCP_HOST, "status": status, "refused_at": when, "reason": reason}
    flag, line = data_dir / BLOCK_FLAG, f"{when} {reason}\n"
    stored = False
    try:
        nse_web.write_atomic(data_dir / REFUSAL_STATE, json.dumps(record, indent=2) + "\n")
        stored = True
    except OSError as problem:
        log.error("could not write %s: %s", REFUSAL_STATE.as_posix(), problem)
    try:
        nse_web.write_atomic(flag, line)
        return
    except OSError as problem:
        log.error("could not write %s: %s", BLOCK_FLAG, problem)
    if stored:
        return
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        flag.write_text(line, encoding="utf-8")  # plain write: the rename may be what fails
    except OSError as problem:
        raise nse_web.NseRecordError(
            f"the NSE MCP refusal was NOT recorded under {data_dir} ({problem}). The next run "
            "will not know about it: stop the scheduled task and fix the data folder before any "
            "run."
        ) from problem


def clear_block(data_dir: Path) -> bool:
    """The owner's way out (`qp data nse-mcp-clear`). True if there was anything to clear."""
    found = False
    for path in (data_dir / REFUSAL_STATE, data_dir / BLOCK_FLAG):
        if path.exists():
            nse_web.remove_record(path)
            found = True
    forget_refusal_in_memory()
    return found


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never followed: the target could be a captcha page or another host. urllib then raises the
    3xx as an `HTTPError`, which is a stop."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _post_json(url: str, body: dict[str, Any]) -> Any:
    request = urllib.request.Request(  # noqa: S310 (fixed https URL)
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirects)
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        raw = response.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        text = str(raw.decode("utf-8", errors="replace"))
        if _denial(text):
            return text  # the client records it and stops
        raise ValueError("the answer is not JSON, or is nested too deeply") from error


class NseMcp:
    def __init__(
        self,
        cache_dir: Path | None,
        *,
        data_dir: Path | None = None,  # where a refusal is kept; default `QP_DATA_DIR`
        transport: Transport = _post_json,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], date] = lambda: datetime.now(IST).date(),
    ) -> None:
        self._cache_dir = cache_dir
        folder = os.environ.get("QP_DATA_DIR")
        self._data_dir = data_dir or (Path(folder) if folder else None)
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._today = today
        self._last_call: float | None = None
        self._next_id = 0
        self._sent = 0

    @property
    def requests(self) -> int:
        """Requests sent so far, retries included."""
        return self._sent

    def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        cache_until: date | None = None,
        valid: Callable[[Any], bool] = lambda payload: True,
    ) -> Any:
        """Call a read tool and return its parsed JSON payload. `cache_until` is the latest date
        the answer covers; the answer is cached only if that date is before today and `valid`
        accepts it (errors and not-yet-loaded days are never cached)."""
        if tool not in TOOLS:
            raise NseMcpError(f"tool {tool!r} is not allowed")
        cacheable = (
            self._cache_dir is not None and cache_until is not None and cache_until < self._today()
        )
        key = hashlib.sha256(json.dumps([tool, arguments], sort_keys=True).encode()).hexdigest()
        cached = self._cache_dir / f"{key}.json" if self._cache_dir is not None else None
        if cacheable and cached is not None and cached.exists():
            try:
                return json.loads(cached.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("ignoring unreadable cache file %s", cached.name)
        payload = self._request(tool, arguments)
        if cacheable and cached is not None and valid(payload):
            cached.parent.mkdir(parents=True, exist_ok=True)
            temporary = cached.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, cached)
        return payload

    def _require_clear(self) -> None:
        if reason := block_reason(self._data_dir):
            raise NseMcpBlockedError(f"Blocked: {reason}. Nothing was sent (ADR 0023).")

    def _refuse(self, tool: str, status: int | None, said: str = "") -> NseMcpBlockedError:
        """Latch, record, and return the error to raise. `said` is the wording of a denial that
        came without a refusing status."""
        global _refused  # noqa: PLW0603 (process-wide, on purpose)
        answered = f"HTTP {status}" if status else f"with a refusal ({said[:80]!r})"
        reason = (
            f"{tool}: host {nse_web.MCP_HOST} answered {answered}; no request is sent until "
            "the owner runs `qp data nse-mcp-clear`"
        )
        _refused = reason
        log.warning("NSE MCP refused us: %s", reason)
        if self._data_dir is None:
            log.error("QP_DATA_DIR is not set: the NSE MCP refusal is held for this run only")
        else:
            try:
                record_block(self._data_dir, reason, status)
            except nse_web.NseRecordError as problem:
                log.critical("%s", problem)
                raise nse_web.NseRecordError(f"{problem} Refusal: {reason}") from problem
        return NseMcpBlockedError(f"Blocked: {reason}")

    def _request(self, tool: str, arguments: dict[str, Any]) -> Any:
        self._require_clear()
        self._next_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        reply: Any = None
        for wait in (*RETRY_WAITS, None):
            if self._last_call is not None:
                gap = MIN_INTERVAL - (self._clock() - self._last_call)
                if gap > 0:
                    self._sleep(gap)
            self._require_clear()  # again after the wait, just before sending
            self._last_call = self._clock()
            self._sent += 1
            try:
                reply = self._transport(URL, body)
                break
            except urllib.error.HTTPError as error:
                stop = error.code in nse_web.BLOCKED_STATUSES or error.code in REDIRECTS
                if stop or _error_body_denies(error):
                    raise self._refuse(tool, error.code) from None
                problem = f"HTTP {error.code}"
            except (OSError, ValueError, http.client.HTTPException) as error:
                problem = type(error).__name__
            if wait is None:
                raise NseMcpError(f"{tool}: NSE MCP unreachable ({problem})")
            self._sleep(wait)
        if said := _denial(reply):
            raise self._refuse(tool, None, said)
        return _payload(tool, reply)

    def stock_history(
        self, symbol: str, *, end: date, months: int = 1, series: Sequence[str] = ("EQ",)
    ) -> pl.DataFrame:
        """Raw daily bars up to `end`, only the given series (symbols repeat across series)."""
        if not 1 <= months <= MAX_HISTORY_MONTHS:
            raise NseMcpError(f"stock history is limited to {MAX_HISTORY_MONTHS} months per call")
        args = {"symbol": symbol, "months": months, "endDate": end.isoformat()}
        payload = self.call(
            "get_stock_history",
            args,
            cache_until=end,
            valid=lambda p: (
                isinstance(p, dict)
                and not p.get("error")
                and any(
                    r.get("date") == end.isoformat() and r.get("series") in series
                    for r in p.get("data", [])
                )
            ),
        )
        if not isinstance(payload, dict) or payload.get("error"):
            raise NseMcpError(f"stock history for {symbol}: {_problem(payload)}")
        try:
            rows = [r for r in payload.get("data", []) if r.get("series") in series]
            frame = _history_frame(rows)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise NseMcpError(f"stock history for {symbol}: malformed ({error})") from None
        return frame.sort("date")

    def bulk_quote(self, symbols: Sequence[str]) -> list[dict[str, Any]]:
        """Latest quote per symbol (no series field: screen only, never final evidence)."""
        if len(symbols) > MAX_BULK:
            raise NseMcpError(f"bulk quote takes at most {MAX_BULK} symbols per call")
        payload = self.call("get_bulk_quote", {"symbols": list(symbols)})
        return list(payload.get("quotes", []))

    def corporate_actions(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        args = {"symbol": symbol, "fromDate": start.isoformat(), "toDate": end.isoformat()}
        payload = self.call(
            "get_corporate_actions",
            args,
            cache_until=end,
            valid=lambda p: isinstance(p, dict) and not p.get("error"),
        )
        if not isinstance(payload, dict) or payload.get("error"):
            raise NseMcpError(f"corporate actions for {symbol}: {_problem(payload)}")
        if payload.get("warning"):
            log.warning("corporate actions for %s: %s", symbol, payload["warning"])
        actions = payload.get("actions", [])
        return [dict(action) for action in actions] if isinstance(actions, list) else []

    def index_history(self, index: str, *, end: date, months: int = MAX_INDEX_MONTHS) -> Any:
        if not 1 <= months <= MAX_INDEX_MONTHS:
            raise NseMcpError(f"index history is limited to {MAX_INDEX_MONTHS} months per call")
        args = {"indexName": index, "months": months, "endDate": end.isoformat()}
        return self.call("get_index_history", args, cache_until=end)

    def index_valuation(self, index: str, *, on: date, months: int = 24) -> Any:
        args = {"indexName": index, "months": months, "date": on.isoformat()}
        return self.call("get_index_valuation", args, cache_until=on)

    def market_breadth(self, on: date) -> Any:
        return self.call("get_market_breadth", {"date": on.isoformat()}, cache_until=on)

    def market_mood(self, on: date) -> Any:
        return self.call("get_market_mood", {"date": on.isoformat()}, cache_until=on)


def _history_frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    frame = pl.DataFrame(
        {
            "date": [date.fromisoformat(r["date"]) for r in rows],
            "symbol": [str(r["symbol"]) for r in rows],
            "series": [str(r["series"]) for r in rows],
            "open": [float(r["open"]) for r in rows],
            "high": [float(r["high"]) for r in rows],
            "low": [float(r["low"]) for r in rows],
            "close": [float(r["close"]) for r in rows],
            "prev_close": [float(r["prevClose"]) for r in rows],
            "volume": [int(r["volume"]) for r in rows],
        },
        schema={
            "date": pl.Date(),
            "symbol": pl.String(),
            "series": pl.String(),
            "open": pl.Float64(),
            "high": pl.Float64(),
            "low": pl.Float64(),
            "close": pl.Float64(),
            "prev_close": pl.Float64(),
            "volume": pl.Int64(),
        },
    )
    return frame


def _problem(payload: Any) -> str:
    return _words(payload.get("error")) if isinstance(payload, dict) else "unexpected reply"


def _payload(tool: str, reply: Any) -> Any:
    if not isinstance(reply, dict):
        raise NseMcpError(f"{tool}: reply is not JSON-RPC")
    if "error" in reply:
        error = reply["error"]
        message = error.get("message", error) if isinstance(error, dict) else error
        raise NseMcpError(f"{tool}: {_words(message)[:200]}")
    result = reply.get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(content, list):
        raise NseMcpError(f"{tool}: reply has no content")
    text = "".join(
        str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
    )
    if result.get("isError"):
        raise NseMcpError(f"{tool}: {text[:200]}")
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise NseMcpError(f"{tool}: answer is not JSON ({text[:80]!r})") from None


@dataclass
class CheckReport:
    session: date
    checked: int = 0
    mismatches: dict[str, tuple[float, float]] = field(default_factory=dict)  # stored, NSE close
    volume_only: list[str] = field(default_factory=list)  # close equal, volume differs: warning
    unverified: list[str] = field(default_factory=list)
    not_sampled: int = 0  # bulk quotes were for another day: only a sample was checked
    accepted: dict[str, str] = field(default_factory=dict)  # owner-accepted differences
    lag_problem: bool = False  # bulk quotes past the session on a normal night: lag assumption
    bulk_current: bool = False  # some bulk quote was for the session
    blocked: str = ""  # why the check was cut short by a refusal
    bulk_past: bool = False  # some bulk quote was for a later day than the session
    confirmed: dict[str, float] = field(default_factory=dict)  # symbol -> stored close NSE agreed
    in_scope: int = 0  # daily symbols a full day should hold; 0: not known
    held: int = 0  # daily symbols with a stored close for the session

    @property
    def status(self) -> str:
        """`suspect`: a close confirmed different; `blocked`: the server refused us;
        `incomplete`: too few symbols confirmed;
        `sampled`: a reproducible sample confirmed (the bulk quotes were for another day)."""
        if self.mismatches:
            return "suspect"
        if self.blocked:
            return "blocked"
        if self.lag_problem:
            return "incomplete"
        tried = self.checked + len(self.unverified)
        if self.checked == 0 or len(self.unverified) > MAX_UNVERIFIED_SHARE * tried:
            return "incomplete"
        return "sampled" if self.not_sampled else "ok"

    @property
    def lag_only(self) -> bool:
        """`incomplete` for one reason only: NSE's bulk quotes had moved past the session on a
        normal night and every symbol re-checked on `EQ` history was confirmed. Also required:
        closes held for at least `MIN_HELD_SHARE` of `in_scope`, and at least a whole sample
        confirmed (`in_scope` closes if that is smaller). Not a pass, and neutral in the run's
        count of unchecked sessions (ADR 0024)."""
        return (
            self.status == "incomplete"  # so no mismatch and no refusal
            and self.lag_problem
            and self.bulk_past
            and not self.unverified
            and self.in_scope > 0
            and self.held / self.in_scope >= MIN_HELD_SHARE
            and self.checked >= min(MAX_RECHECKS, self.in_scope)
        )


def _number(value: Any) -> float | None:
    """`value` as a finite number, else None. NaN fails no `>` test, so it must never get there."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return float(value) if math.isfinite(value) else None


def _is_later(quoted: Any, session: date) -> bool:
    try:
        return date.fromisoformat(str(quoted)) > session
    except ValueError:
        return False


def _sample_order(symbol: str, session: date) -> str:
    """A fixed pseudo-random order per session, so a rerun checks the same sample."""
    return hashlib.sha256(f"{session}:{symbol}".encode()).hexdigest()


def _recheck_on_history(
    api: NseMcp,
    rows: Mapping[str, Mapping[str, Any]],
    symbols: Sequence[str],
    session: date,
    report: CheckReport,
) -> None:
    """Check `symbols` on their `EQ`, `BE` or `BZ` history for `session`, updating `report`."""
    for symbol in symbols:
        mine = rows[symbol]
        try:
            history = api.stock_history(symbol, end=session, months=1, series=HELD_SERIES)
            eq = history.filter(pl.col("date") == session)
        except NseMcpBlockedError:
            raise
        except NseMcpError as error:
            log.warning("%s %s: EQ history unavailable (%s)", symbol, session, error)
            report.unverified.append(symbol)
            continue
        if eq.height != 1:  # none, or two series that day: which one is ours is not known
            report.unverified.append(symbol)
            continue
        ours, theirs = _number(mine["close"]), _number(eq["close"][0])
        if ours is None or theirs is None:
            log.warning("%s %s: a close is not a finite number", symbol, session)
            report.unverified.append(symbol)
        elif not abs(ours - theirs) <= CLOSE_TOLERANCE:
            report.mismatches[symbol] = (ours, theirs)
        else:
            report.checked += 1
            report.confirmed[symbol] = mine["close"]
            if abs(mine["volume"] - eq["volume"][0]) > VOLUME_TOLERANCE:
                report.volume_only.append(symbol)


def check_closes(
    api: NseMcp,
    stored: pl.DataFrame,
    session: date,
    *,
    required: Sequence[str] = (),
    priority: Sequence[str] = (),
    accepted: Mapping[str, str] | None = None,
) -> CheckReport:
    """Compare stored closes and volumes for `session` (columns symbol, close, volume) with NSE.

    Bulk quotes (50 per call) confirm symbols whose quote is for `session` and equal. Other
    symbols are checked on `EQ` history for `session`, at most `MAX_RECHECKS` per run, the
    `required` symbols (earlier mismatches) always, beyond the cap, then `priority` symbols (e.g.
    broker rows) first; bulk quotes do not say which series they are. When no bulk quote is for
    `session` (an older session), a fixed sample is checked and the rest counted as not sampled.
    Nothing unconfirmed counts as checked. `accepted` symbols (owner-accepted differences, with
    a reason) are not compared. A refusal ends the check: `blocked` is set, and mismatches
    confirmed before it are kept."""
    if not stored["symbol"].is_unique().all():
        raise NseMcpError(f"{session}: stored closes hold a symbol twice")
    report = CheckReport(session)
    held = set(stored["symbol"])
    report.accepted = {k: v for k, v in (accepted or {}).items() if k in held}
    rows = {
        r["symbol"]: r for r in stored.iter_rows(named=True) if r["symbol"] not in report.accepted
    }
    try:
        _compare(api, rows, session, report, required=required, priority=priority)
    except NseMcpBlockedError as error:
        report.blocked = str(error)
    return report


def _compare(
    api: NseMcp,
    rows: Mapping[str, Mapping[str, Any]],
    session: date,
    report: CheckReport,
    *,
    required: Sequence[str],
    priority: Sequence[str],
) -> None:
    symbols = sorted(rows)
    recheck: list[str] = []
    bulk_current = False
    for start in range(0, len(symbols), MAX_BULK):
        batch = symbols[start : start + MAX_BULK]
        quotes = {str(q.get("symbol", "")): q for q in api.bulk_quote(batch) if isinstance(q, dict)}
        for symbol in batch:
            quote, mine = quotes.get(symbol), rows[symbol]
            close = _number(quote.get("close")) if quote else None
            volume = _number(quote.get("volume")) if quote else None
            same_day = quote is not None and quote.get("date") == session.isoformat()
            bulk_current = bulk_current or same_day
            if quote is not None and _is_later(quote.get("date"), session):
                report.bulk_past = True
            ours = _number(mine["close"])
            equal = (
                same_day
                and ours is not None
                and close is not None
                and volume is not None
                and abs(ours - close) <= CLOSE_TOLERANCE
                and abs(mine["volume"] - volume) <= VOLUME_TOLERANCE
            )
            if equal:
                report.checked += 1
                report.confirmed[symbol] = mine["close"]
                continue
            recheck.append(symbol)
    must = [s for s in required if s in rows]
    recheck = [s for s in recheck if s not in must]
    first = [s for s in priority if s in recheck]
    rest = [s for s in recheck if s not in first]
    report.bulk_current = bulk_current
    if not bulk_current:  # a sample: priority rows too, or a broker night repeats the same ones
        first.sort(key=lambda s: _sample_order(s, session))
        rest.sort(key=lambda s: _sample_order(s, session))
    recheck = first + rest
    _recheck_on_history(api, rows, must, session, report)
    _recheck_on_history(api, rows, recheck[:MAX_RECHECKS], session, report)
    if bulk_current:
        report.unverified.extend(recheck[MAX_RECHECKS:])
    else:
        report.not_sampled = len(recheck[MAX_RECHECKS:])


# the delivery series a holding can be in; BE and BZ are sold, never bought (rules rewrite, fix 10)
HELD_SERIES = ("EQ", "BE", "BZ")


def stored_closes(prices: pl.DataFrame, broker: pl.DataFrame, session: date) -> pl.DataFrame:
    """Closes held for `session`: the bhavcopy row where present, else the broker row.
    Columns symbol, close, volume, source (`bhavcopy` or `smartapi`)."""
    columns = ["symbol", "close", "volume"]
    bhav = (
        prices.filter((pl.col("date") == session) & pl.col("series").is_in(HELD_SERIES))
        # BE or BZ only where there is no EQ row; a doubled row stays, and is refused later
        .filter((pl.col("series") == "EQ") | ~(pl.col("series") == "EQ").any().over("symbol"))
        .select(columns)
        .with_columns(pl.lit("bhavcopy").alias("source"))
    )
    extra = (
        broker.filter(pl.col("date") == session)
        .select(columns)
        .with_columns(pl.lit("smartapi").alias("source"))
    )
    extra = extra.join(bhav.select("symbol"), on="symbol", how="anti")
    return pl.concat([bhav, extra])


def read_report(folder: Path, session: date) -> dict[str, Any]:
    target = folder / f"{session.isoformat()}.json"
    try:
        content = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def read_status(folder: Path, session: date) -> str | None:
    status = read_report(folder, session).get("status")
    return str(status) if status is not None else None


def accepted_differences(folder: Path, session: date) -> dict[str, str]:
    """Owner-accepted differences from `accepted.json`: {"YYYY-MM-DD": {"SYMBOL": "reason"}}."""
    try:
        content = json.loads((folder / "accepted.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    day = content.get(session.isoformat(), {}) if isinstance(content, dict) else {}
    return {str(k): str(v) for k, v in day.items()} if isinstance(day, dict) else {}


def _earlier_reports(folder: Path, before: date) -> Iterator[dict[str, Any]]:
    """The reports for sessions before `before`, newest first ({} for an unreadable one)."""
    names = sorted(
        (p.stem for p in folder.glob("*.json") if p.stem < before.isoformat()), reverse=True
    )
    for name in names:
        yield read_report(folder, date.fromisoformat(name))


def recent_statuses(folder: Path, before: date, count: int) -> list[str]:
    """Statuses of the latest `count` reports for sessions before `before`, newest first. A partly
    verified one (`lag_only`, ADR 0024) is neutral: it is passed over."""
    found: list[str] = []
    for report in _earlier_reports(folder, before):
        if len(found) == count:
            break
        if report.get("lag_only") is not True:
            status = report.get("status")
            found.append(str(status) if status is not None else "unreadable")
    return found


def since_last_pass(folder: Path, session: date) -> tuple[int, int]:
    """Before `session`, since the last passing check: the sessions reported on, and how many of
    them were partly verified (`lag_only`)."""
    unpassed = partly = 0
    for report in _earlier_reports(folder, session):
        if str(report.get("status")) in PASSING:
            break
        unpassed += 1
        partly += report.get("lag_only") is True
    return unpassed, partly


NO_CLOSE = "no stored EQ close"


@dataclass(frozen=True)
class CloseVerification:
    """Which of the closes asked about for `session` are not verified, and why."""

    session: date
    asked: int
    unverified: dict[str, str]  # symbol -> reason
    official_day: bool = False  # the session's official bhavcopy is stored

    @property
    def verified(self) -> bool:
        """True only if something was asked about and every one of them is verified."""
        return self.asked > 0 and not self.unverified

    @property
    def traded_unverified(self) -> tuple[str, ...]:
        """Those with a stored close that is not verified: a name with no close did not trade."""
        return tuple(s for s, why in self.unverified.items() if why != NO_CLOSE)


def close_verification(
    data_dir: Path, session: date, symbols: Collection[str] | None = None
) -> CloseVerification:
    """Whether the stored `EQ` closes of `symbols` for `session` (all held, if None) may be used
    for orders, fills or P&L. A close is verified if it is the official bhavcopy's row, or the
    nightly check confirmed that very close against NSE. Nothing is verified on a session that is
    suspect or whose report cannot be read. A passing status alone verifies nothing: a `sampled`
    check compares only some of the symbols."""
    guard.require_years(data_dir / "prices_daily", "close_verification")
    rows = scan_prices(data_dir).filter(pl.col("date") == session).collect()
    held = dict(
        stored_closes(rows, read_broker_prices(data_dir), session)
        .select("symbol", "close")
        .iter_rows()
    )
    official = set(
        rows.filter(pl.col("series").is_in(HELD_SERIES))
        .filter((pl.col("series") == "EQ") | ~(pl.col("series") == "EQ").any().over("symbol"))
        .filter(pl.col("source") == OFFICIAL_SOURCE)["symbol"]
    )
    folder = data_dir / "checks" / "nse_mcp"
    report = read_report(folder, session)
    distrust = ""
    if not report and (folder / f"{session.isoformat()}.json").exists():
        distrust = "the NSE check report for the session cannot be read"
    elif report.get("status") == "suspect":
        distrust = "the session is suspect: NSE showed a different close"
    found = report.get("confirmed")
    confirmed: dict[str, Any] = found if isinstance(found, dict) else {}
    stored = stored_closes(rows, read_broker_prices(data_dir), session)["symbol"]
    doubled = set(stored.filter(stored.is_duplicated()))
    asked = sorted(set(held) if symbols is None else set(symbols))
    unverified: dict[str, str] = {}
    for symbol in asked:
        agreed = _number(confirmed.get(symbol))
        if symbol in doubled:
            unverified[symbol] = "two stored closes: which one is held is not known"
        elif symbol not in held:
            unverified[symbol] = NO_CLOSE
        elif distrust:
            unverified[symbol] = distrust
        elif (ours := _number(held[symbol])) is None:
            unverified[symbol] = "the stored close is not a finite number"
        elif symbol not in official and (
            agreed is None or not abs(ours - agreed) <= CLOSE_TOLERANCE
        ):
            unverified[symbol] = "not the official bhavcopy close and not confirmed against NSE"
    return CloseVerification(session, len(asked), unverified, bool(official))


def write_report(folder: Path, report: CheckReport, status: str, detail: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{report.session.isoformat()}.json"
    content = {
        "session": report.session.isoformat(),
        "status": status,
        "detail": detail,
        "checked": report.checked,
        "mismatches": {k: list(v) for k, v in report.mismatches.items()},
        "volume_only": sorted(report.volume_only),
        "unverified": sorted(report.unverified),
        "not_sampled": report.not_sampled,
        "accepted": report.accepted,
        "lag_problem": report.lag_problem,
        "lag_only": report.lag_only,
        "bulk_past": report.bulk_past,
        "confirmed": report.confirmed,
        "in_scope": report.in_scope,
        "held": report.held,
        "source": "nse_mcp",
        "note": "checked a session after its decisions were made; orders were not gated by it",
    }
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(content, indent=1), encoding="utf-8")
    os.replace(temporary, target)
    return target
