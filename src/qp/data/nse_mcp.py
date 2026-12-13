"""Client for NSE's official bhavcopy MCP server (read-only, no login), and the nightly check of
stored closes against it (docs/research/nse-mcp-evaluation.md, ADR 0014).

Rules: at most one call per second; only listed read tools (never `force_gc`); answers about a
past date are cached under `QP_DATA_DIR/cache/nse_mcp/`; symbols are not unique across series,
so history is filtered to `EQ` and a bulk-quote mismatch is re-checked on `EQ` history.
"""

import hashlib
import http.client
import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

from qp.data.calendar import IST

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
VOLUME_TOLERANCE = 1  # shares
USER_AGENT = "qp/0.1 (personal research)"
log = logging.getLogger("qp.data.nse_mcp")

Transport = Callable[[str, dict[str, Any]], Any]


class NseMcpError(Exception):
    """An NSE MCP call failed or answered with an error."""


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
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


class NseMcp:
    def __init__(
        self,
        cache_dir: Path | None,
        *,
        transport: Transport = _post_json,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], date] = lambda: datetime.now(IST).date(),
    ) -> None:
        self._cache_dir = cache_dir
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._today = today
        self._last_call: float | None = None
        self._next_id = 0

    @property
    def requests(self) -> int:
        """Requests sent so far, retries included."""
        return self._next_id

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

    def _request(self, tool: str, arguments: dict[str, Any]) -> Any:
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
            self._last_call = self._clock()
            try:
                reply = self._transport(URL, body)
                break
            except urllib.error.HTTPError as error:
                problem = f"HTTP {error.code}"
            except (OSError, ValueError, http.client.HTTPException) as error:
                problem = type(error).__name__
            if wait is None:
                raise NseMcpError(f"{tool}: NSE MCP unreachable ({problem})")
            self._sleep(wait)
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
            problem = payload.get("error") if isinstance(payload, dict) else "unexpected reply"
            raise NseMcpError(f"corporate actions for {symbol}: {problem}")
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
    return str(payload.get("error")) if isinstance(payload, dict) else "unexpected reply"


def _payload(tool: str, reply: Any) -> Any:
    if not isinstance(reply, dict):
        raise NseMcpError(f"{tool}: reply is not JSON-RPC")
    if "error" in reply:
        error = reply["error"]
        message = error.get("message", error) if isinstance(error, dict) else error
        raise NseMcpError(f"{tool}: {message}")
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
    except ValueError:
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

    @property
    def status(self) -> str:
        """`suspect`: a close confirmed different; `incomplete`: too few symbols confirmed;
        `sampled`: a reproducible sample confirmed (the bulk quotes were for another day)."""
        if self.mismatches:
            return "suspect"
        if self.lag_problem:
            return "incomplete"
        tried = self.checked + len(self.unverified)
        if self.checked == 0 or len(self.unverified) > MAX_UNVERIFIED_SHARE * tried:
            return "incomplete"
        return "sampled" if self.not_sampled else "ok"


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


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
    """Check `symbols` on `EQ` history for `session`, updating `report`."""
    for symbol in symbols:
        mine = rows[symbol]
        try:
            eq = api.stock_history(symbol, end=session, months=1).filter(pl.col("date") == session)
        except NseMcpError as error:
            log.warning("%s %s: EQ history unavailable (%s)", symbol, session, error)
            report.unverified.append(symbol)
            continue
        if eq.is_empty():
            report.unverified.append(symbol)
        elif abs(mine["close"] - eq["close"][0]) > CLOSE_TOLERANCE:
            report.mismatches[symbol] = (mine["close"], eq["close"][0])
        else:
            report.checked += 1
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
    a reason) are not compared."""
    if not stored["symbol"].is_unique().all():
        raise NseMcpError(f"{session}: stored closes hold a symbol twice")
    report = CheckReport(session)
    held = set(stored["symbol"])
    report.accepted = {k: v for k, v in (accepted or {}).items() if k in held}
    rows = {
        r["symbol"]: r for r in stored.iter_rows(named=True) if r["symbol"] not in report.accepted
    }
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
            equal = (
                same_day
                and close is not None
                and volume is not None
                and abs(mine["close"] - close) <= CLOSE_TOLERANCE
                and abs(mine["volume"] - volume) <= VOLUME_TOLERANCE
            )
            if equal:
                report.checked += 1
                continue
            recheck.append(symbol)
    must = [s for s in required if s in rows]
    recheck = [s for s in recheck if s not in must]
    first = [s for s in priority if s in recheck]
    rest = [s for s in recheck if s not in first]
    report.bulk_current = bulk_current
    if not bulk_current:
        rest.sort(key=lambda s: _sample_order(s, session))
    recheck = first + rest
    _recheck_on_history(api, rows, must, session, report)
    _recheck_on_history(api, rows, recheck[:MAX_RECHECKS], session, report)
    if bulk_current:
        report.unverified.extend(recheck[MAX_RECHECKS:])
    else:
        report.not_sampled = len(recheck[MAX_RECHECKS:])
    return report


def stored_closes(prices: pl.DataFrame, broker: pl.DataFrame, session: date) -> pl.DataFrame:
    """Closes held for `session`: the bhavcopy row where present, else the broker row.
    Columns symbol, close, volume, source (`bhavcopy` or `smartapi`)."""
    columns = ["symbol", "close", "volume"]
    bhav = (
        prices.filter((pl.col("date") == session) & (pl.col("series") == "EQ"))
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


def recent_statuses(folder: Path, before: date, count: int) -> list[str]:
    """Statuses of the latest `count` reports for sessions before `before`, newest first."""
    names = sorted(
        (p.stem for p in folder.glob("*.json") if p.stem < before.isoformat()), reverse=True
    )
    return [read_status(folder, date.fromisoformat(n)) or "unreadable" for n in names[:count]]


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
        "source": "nse_mcp",
        "note": "checked a session after its decisions were made; orders were not gated by it",
    }
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(content, indent=1), encoding="utf-8")
    os.replace(temporary, target)
    return target
