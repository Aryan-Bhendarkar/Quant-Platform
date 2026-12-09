"""Client for NSE's official bhavcopy MCP server (read-only, no login), and the nightly check of
stored closes against it (docs/research/nse-mcp-evaluation.md, ADR 0014).

Rules: at most one call per second; only listed read tools (never `force_gc`); answers about a
past date are cached under `QP_DATA_DIR/cache/nse_mcp/`; symbols are not unique across series,
so history is filtered to `EQ` and a bulk-quote mismatch is re-checked on `EQ` history.
"""

import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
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

    def call(self, tool: str, arguments: dict[str, Any], *, cache_until: date | None = None) -> Any:
        """Call a read tool and return its parsed JSON payload. `cache_until` is the latest date
        the answer covers; it is cached only if that date is before today."""
        if tool not in TOOLS:
            raise NseMcpError(f"tool {tool!r} is not allowed")
        cacheable = self._cache_dir is not None and cache_until is not None
        cacheable = cacheable and cache_until is not None and cache_until < self._today()
        key = hashlib.sha256(json.dumps([tool, arguments], sort_keys=True).encode()).hexdigest()
        cached = self._cache_dir / f"{key}.json" if self._cache_dir is not None else None
        if cacheable and cached is not None and cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))
        payload = self._request(tool, arguments)
        if cacheable and cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(payload), encoding="utf-8")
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
            except (OSError, ValueError) as error:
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
        payload = self.call("get_stock_history", args, cache_until=end)
        rows = [r for r in payload.get("data", []) if r.get("series") in series]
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
        return frame.sort("date")

    def bulk_quote(self, symbols: Sequence[str]) -> list[dict[str, Any]]:
        """Latest quote per symbol (no series field: screen only, never final evidence)."""
        if len(symbols) > MAX_BULK:
            raise NseMcpError(f"bulk quote takes at most {MAX_BULK} symbols per call")
        payload = self.call("get_bulk_quote", {"symbols": list(symbols)})
        return list(payload.get("quotes", []))

    def corporate_actions(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        args = {"symbol": symbol, "fromDate": start.isoformat(), "toDate": end.isoformat()}
        payload = self.call("get_corporate_actions", args, cache_until=end)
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


def _payload(tool: str, reply: Any) -> Any:
    if not isinstance(reply, dict):
        raise NseMcpError(f"{tool}: reply is not JSON-RPC")
    if "error" in reply:
        error = reply["error"]
        message = error.get("message", error) if isinstance(error, dict) else error
        raise NseMcpError(f"{tool}: {message}")
    result = reply.get("result", {})
    texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
    text = "".join(texts)
    if result.get("isError"):
        raise NseMcpError(f"{tool}: {text[:200]}")
    try:
        return json.loads(text)
    except ValueError as error:
        raise NseMcpError(f"{tool}: answer is not JSON ({text[:80]!r})") from error


@dataclass
class CheckReport:
    session: date
    checked: int = 0
    mismatches: dict[str, tuple[float, float]] = field(default_factory=dict)  # stored, NSE
    unverified: list[str] = field(default_factory=list)


def _differs(close: float, volume: int, other_close: float, other_volume: int) -> bool:
    return (
        abs(close - other_close) > CLOSE_TOLERANCE or abs(volume - other_volume) > VOLUME_TOLERANCE
    )


def check_closes(api: NseMcp, stored: pl.DataFrame, session: date) -> CheckReport:
    """Compare stored closes and volumes for `session` (columns symbol, close, volume) with NSE.

    Bulk quotes screen all symbols in calls of 50; a quote for another day or an unknown symbol
    leaves the symbol unverified. A mismatch is re-checked on `EQ` history before it counts,
    because bulk quotes do not say which series they are."""
    report = CheckReport(session)
    rows = {r["symbol"]: r for r in stored.iter_rows(named=True)}
    symbols = sorted(rows)
    for start in range(0, len(symbols), MAX_BULK):
        for quote in api.bulk_quote(symbols[start : start + MAX_BULK]):
            symbol = str(quote.get("symbol", ""))
            mine = rows.get(symbol)
            if mine is None:
                continue
            if quote.get("error") or quote.get("date") != session.isoformat():
                report.unverified.append(symbol)
                continue
            report.checked += 1
            if not _differs(mine["close"], mine["volume"], quote["close"], quote["volume"]):
                continue
            eq = api.stock_history(symbol, end=session, months=1).filter(pl.col("date") == session)
            if eq.is_empty():
                report.unverified.append(symbol)
                report.checked -= 1
            elif _differs(mine["close"], mine["volume"], eq["close"][0], eq["volume"][0]):
                report.mismatches[symbol] = (mine["close"], eq["close"][0])
    return report


def stored_closes(prices: pl.DataFrame, broker: pl.DataFrame, session: date) -> pl.DataFrame:
    """Closes held for `session`: the bhavcopy row where present, else the broker row."""
    columns = ["symbol", "close", "volume"]
    bhav = prices.filter((pl.col("date") == session) & (pl.col("series") == "EQ")).select(columns)
    extra = broker.filter(pl.col("date") == session).select(columns)
    extra = extra.join(bhav.select("symbol"), on="symbol", how="anti")
    return pl.concat([bhav, extra])


def write_report(folder: Path, report: CheckReport, status: str, detail: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{report.session.isoformat()}.json"
    content = {
        "session": report.session.isoformat(),
        "status": status,
        "detail": detail,
        "checked": report.checked,
        "mismatches": {k: list(v) for k, v in report.mismatches.items()},
        "unverified": sorted(report.unverified),
        "source": "nse_mcp",
    }
    target.write_text(json.dumps(content, indent=1), encoding="utf-8")
    return target
