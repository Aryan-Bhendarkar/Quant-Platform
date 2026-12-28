"""Angel One SmartAPI daily candles, stored apart from the bhavcopy (ADR 0013).

A small client of our own instead of the `smartapi-python` SDK: the SDK writes request headers and
bodies (API key, PIN, TOTP) to a log file on errors, which CLAUDE.md rule 7 forbids. Endpoints,
headers, limits and the response shape follow the official docs (smartapi.angelbroking.com/docs:
User, Historical, Instruments, RateLimit), read on 2026-12-09.

Errors carry only the API's own message and error code, never a header, body or token.
"""

import base64
import hashlib
import hmac
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import polars as pl

from qp.data.bhavcopy import SCHEMA as BHAVCOPY_SCHEMA
from qp.data.calendar import CLOSE_KNOWN_AT, IST
from qp.data.store import scan_prices
from qp.validation import guard

# The two documented API hosts. v2 first: v1 refused candle requests with 403 on 2026-12-09.
HOSTS = ("apiconnect-v2.angelone.in", "apiconnect.angelone.in")
LOGIN = "/rest/auth/angelbroking/user/v1/loginByPassword"
LOGOUT = "/rest/secure/angelbroking/user/v1/logout"
CANDLES = "/rest/secure/angelbroking/historical/v1/getCandleData"
SCRIP_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
MAX_DAYS_PER_REQUEST = 2000  # ONE_DAY interval
MIN_CANDLE_INTERVAL = 1.8  # seconds; documented limits 2/s, 40/min, 2,000/h (the tightest)
TIMEOUT_SECONDS = 20
# SmartAPI history is split- and bonus-adjusted (checked 2026-12-09 against the 2005-01-03
# bhavcopy: TCS 8x, NIFTYBEES 10x), so only candles fetched soon after their session are as traded.
MAX_FETCH_DELAY = timedelta(days=10)
# A candle fetched before this time on its own session day may not carry NSE's official close yet
# (closing process ends about 16:00 IST; unproven for SmartAPI, so wait until the bhavcopy is out).
FINAL_AFTER = clock_time(18, 0)
CLOSE_TOLERANCE = 0.01  # rupees
VOLUME_TOLERANCE = 1  # shares
RETRY_STATUSES = frozenset({403, 429})
RETRY_WAITS = (3.0, 10.0)  # seconds before each retry of a rate-limited candle request
MAX_ERROR_BODY = 4096  # bytes of an error reply kept
MAX_ERROR_TEXT = 160  # characters of a non-JSON error reply shown
USER_AGENT = "qp/0.1 (personal research)"
CANDLE_FIELDS = 6  # timestamp, open, high, low, close, volume
ENV_NAMES = {
    "api_key": "SMARTAPI_API_KEY",
    "client_code": "SMARTAPI_CLIENT_CODE",
    "pin": "SMARTAPI_PIN",
    "totp_secret": "SMARTAPI_TOTP_SECRET",
}
BROKER_SCHEMA: dict[str, pl.DataType] = {
    "date": pl.Date(),
    "symbol": pl.String(),
    "series": pl.String(),
    "token": pl.String(),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "volume": pl.Int64(),
    "source": pl.String(),
    "as_of": BHAVCOPY_SCHEMA["as_of"],
    "fetched_at": pl.Datetime("us", "UTC"),
}
KEY = ["date", "symbol", "series"]

Transport = Callable[[str, dict[str, str], dict[str, Any]], Any]


class SmartApiError(Exception):
    """A SmartAPI call failed. The message never contains credentials or tokens."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Credentials:
    api_key: str = field(repr=False)
    client_code: str = field(repr=False)
    pin: str = field(repr=False)
    totp_secret: str = field(repr=False)

    @classmethod
    def from_env(cls) -> Self:
        values = {key: os.environ.get(name, "") for key, name in ENV_NAMES.items()}
        if missing := [ENV_NAMES[key] for key, value in values.items() if not value]:
            raise SmartApiError(f"not set: {', '.join(missing)}")
        return cls(**values)


def totp(secret_base32: str, now: datetime, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 time-based one-time password (SHA-1), as authenticator apps compute it."""
    secret = secret_base32.replace(" ", "").upper()
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int(now.timestamp()) // step
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % 10**digits).zfill(digits)


class HttpStatusError(Exception):
    """A non-2xx reply. Holds the server's body so its message can be shown (masked)."""

    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def _post_json(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
    request = urllib.request.Request(  # noqa: S310 (fixed https URL)
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise HttpStatusError(error.code, error.read()[:MAX_ERROR_BODY]) from None


def _server_detail(body: bytes) -> str:
    """The API's message and error code if the body is JSON, else a short text excerpt."""
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return f"{parsed.get('message', '')} {parsed.get('errorcode', '')}".strip()
    text = body.decode("utf-8", errors="replace")
    return " ".join(text.split())[:MAX_ERROR_TEXT]


def _root() -> str:
    """The API host: v2 by default, or `SMARTAPI_HOST` if it names the other documented host."""
    host = os.environ.get("SMARTAPI_HOST", HOSTS[0]).strip()
    if host not in HOSTS:
        raise SmartApiError(f"SMARTAPI_HOST must be one of {', '.join(HOSTS)}")
    return f"https://{host}"


def _local_ip() -> str:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


class SmartApiClient:
    """Login, daily candles and logout. Use as a context manager so the session is closed."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        transport: Transport = _post_json,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._credentials = credentials
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._jwt: str | None = None
        self._last_candle_call: float | None = None

    def __enter__(self) -> Self:
        self.login()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._jwt is not None:
            try:
                self._call(LOGOUT, {"clientcode": self._credentials.client_code})
            finally:
                self._jwt = None

    def _headers(self) -> dict[str, str]:
        local_ip = _local_ip()
        headers = {
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": local_ip,
            "X-ClientPublicIP": os.environ.get("SMARTAPI_PUBLIC_IP", local_ip),
            "X-MACAddress": ":".join(
                f"{(uuid.getnode() >> s) & 0xFF:02x}" for s in range(40, -1, -8)
            ),
            "X-PrivateKey": self._credentials.api_key,
        }
        if self._jwt is not None:
            headers["Authorization"] = f"Bearer {self._jwt}"
        return headers

    def _mask(self, text: str) -> str:
        """Remove any credential or session token the server may have echoed back."""
        c = self._credentials
        for secret in (c.api_key, c.pin, c.totp_secret, c.client_code, self._jwt):
            if secret:
                text = text.replace(secret, "***")
        return text

    def _call(self, path: str, body: dict[str, Any]) -> Any:
        try:
            reply = self._transport(_root() + path, self._headers(), body)
        except HttpStatusError as error:
            detail = self._mask(_server_detail(error.body))
            raise SmartApiError(
                f"{path}: HTTP {error.status} {detail}".strip(), status=error.status
            ) from None
        except (OSError, ValueError) as error:
            raise SmartApiError(f"{path}: {type(error).__name__}") from None
        if not isinstance(reply, dict) or reply.get("status") is not True:
            message = reply.get("message", "") if isinstance(reply, dict) else "not JSON"
            code = reply.get("errorcode", "") if isinstance(reply, dict) else ""
            raise SmartApiError(self._mask(f"{path}: {message} {code}".strip()))
        return reply.get("data")

    def login(self) -> None:
        c = self._credentials
        body = {
            "clientcode": c.client_code,
            "password": c.pin,
            "totp": totp(c.totp_secret, self._now()),
        }
        data = self._call(LOGIN, body)
        jwt = data.get("jwtToken") if isinstance(data, dict) else None
        if not isinstance(jwt, str) or not jwt:
            raise SmartApiError(f"{LOGIN}: no session token in the reply")
        self._jwt = jwt

    def daily_candles(self, token: str, start: date, end: date) -> list[list[Any]]:
        if self._jwt is None:
            raise SmartApiError("not logged in")
        if (end - start).days + 1 > MAX_DAYS_PER_REQUEST:
            raise SmartApiError(f"{start} to {end} exceeds {MAX_DAYS_PER_REQUEST} days per request")
        if self._last_candle_call is not None:
            wait = MIN_CANDLE_INTERVAL - (self._clock() - self._last_candle_call)
            if wait > 0:
                self._sleep(wait)
        body = {
            "exchange": "NSE",
            "symboltoken": token,
            "interval": "ONE_DAY",
            "fromdate": f"{start:%Y-%m-%d} 00:00",
            "todate": f"{end:%Y-%m-%d} 23:59",
        }
        data: Any = None
        for retry_wait in (*RETRY_WAITS, None):
            self._last_candle_call = self._clock()
            try:
                data = self._call(CANDLES, body)
                break
            except SmartApiError as error:
                # SmartAPI answers 403 "exceeding access rate" even at low rates; wait and retry
                if error.status not in RETRY_STATUSES or retry_wait is None:
                    raise
                self._sleep(retry_wait)
        if data is None:
            return []
        if not isinstance(data, list):
            raise SmartApiError(f"{CANDLES}: unexpected reply shape")
        return data


def candles_frame(
    rows: list[list[Any]],
    *,
    symbol: str,
    instrument: str,
    sessions: Collection[date],
    fetched_at: datetime,
) -> pl.DataFrame:
    """Daily candles as rows for `prices_broker`, keeping only the requested completed sessions."""
    records = []
    for row in rows:
        if not isinstance(row, list) or len(row) != CANDLE_FIELDS:
            raise SmartApiError(f"{symbol}: malformed candle {row!r}")
        stamp = datetime.fromisoformat(str(row[0]))
        if stamp.tzinfo is None:
            raise SmartApiError(f"{symbol}: candle timestamp {row[0]!r} has no time zone")
        day = stamp.astimezone(IST).date()
        if day not in sessions:
            continue
        o, h, lo, c = (float(v) for v in row[1:5])
        if min(o, h, lo, c) <= 0 or h < lo or not lo <= o <= h or not lo <= c <= h:
            raise SmartApiError(f"{symbol} {day}: impossible prices {row[1:5]}")
        known_at = datetime.combine(day, CLOSE_KNOWN_AT, IST).astimezone(UTC)
        records.append(
            {
                "date": day,
                "symbol": symbol,
                "series": "EQ",
                "token": instrument,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": int(row[5]),
                "source": "smartapi",
                "as_of": known_at,
                "fetched_at": fetched_at.astimezone(UTC),
            }
        )
    return pl.DataFrame(records, schema=BROKER_SCHEMA)


def tokens_from_scrip_master(content: bytes) -> dict[str, str]:
    """NSE cash-market `-EQ` symbols (stocks and ETFs) mapped to SmartAPI tokens."""
    tokens: dict[str, str] = {}
    for item in json.loads(content):
        name = str(item.get("symbol", ""))
        if str(item.get("exch_seg", "")).upper() == "NSE" and name.endswith("-EQ"):
            symbol = name.removesuffix("-EQ")
            if symbol in tokens:
                raise SmartApiError(f"scrip master lists {symbol} twice; refusing to guess")
            tokens[symbol] = str(item["token"])
    return tokens


def download_scrip_master(data_dir: Path, today: date) -> dict[str, str]:
    """Fetch the daily instrument list once per day and keep the raw file."""
    folder = data_dir / "raw" / "smartapi"
    target = folder / f"scrip_master_{today:%Y-%m-%d}.json"
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with urllib.request.urlopen(SCRIP_MASTER_URL, timeout=60) as response:
                content = response.read()
        except OSError as error:
            raise SmartApiError(f"scrip master: {type(error).__name__}") from None
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(content)
        os.replace(temporary, target)
    return tokens_from_scrip_master(target.read_bytes())


def _year_file(data_dir: Path, year: int) -> Path:
    return data_dir / "prices_broker" / f"year={year}" / "prices.parquet"


def read_broker_prices(data_dir: Path) -> pl.DataFrame:
    """Uncapped, for the daily run and data checks (`guard.OPERATIONAL`)."""
    guard.require_years(data_dir / "prices_broker", "read_broker_prices")
    files = sorted((data_dir / "prices_broker").glob("year=*/prices.parquet"))
    if not files:
        return pl.DataFrame(schema=BROKER_SCHEMA)
    return pl.concat([pl.read_parquet(file, hive_partitioning=False) for file in files])


def is_fresh(frame: pl.DataFrame) -> pl.Series:
    """Rows fetched within `MAX_FETCH_DELAY` of their session: still as traded."""
    return frame.select((pl.col("fetched_at") - pl.col("as_of")) <= MAX_FETCH_DELAY).to_series()


def store_broker_prices(frame: pl.DataFrame, data_dir: Path) -> int:
    """Append new rows. A stored (date, symbol, series) is never replaced. Returns rows added.

    Refuses candles fetched more than `MAX_FETCH_DELAY` after their session: those may be adjusted
    for later splits and bonuses, so they were not knowable on their date (ADR 0013).
    """
    if late := frame.height - int(is_fresh(frame).sum()):
        raise SmartApiError(
            f"{late} candles were fetched more than {MAX_FETCH_DELAY.days} days after their "
            "session; SmartAPI history is split-adjusted, use the bhavcopy for old sessions"
        )
    ist_offset = IST.utcoffset(None) or timedelta(0)
    after_midnight = timedelta(hours=FINAL_AFTER.hour, minutes=FINAL_AFTER.minute) - ist_offset
    final_from = pl.col("date").cast(pl.Datetime("us", "UTC")) + pl.lit(after_midnight)
    if early := frame.filter(pl.col("fetched_at") < final_from).height:
        raise SmartApiError(
            f"{early} candles were fetched before {FINAL_AFTER:%H:%M} IST on their session day; "
            "the close may not be final yet"
        )
    added = 0
    for (year,), part in frame.group_by(pl.col("date").dt.year()):
        target = _year_file(data_dir, int(str(year)))
        stored = (
            pl.read_parquet(target, hive_partitioning=False)
            if target.exists()
            else pl.DataFrame(schema=BROKER_SCHEMA)
        )
        _refuse_restated(part, stored)
        new = part.join(stored.select(KEY), on=KEY, how="anti")
        if new.is_empty():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        pl.concat([stored, new]).sort(KEY).write_parquet(temporary)
        os.replace(temporary, target)
        added += new.height
    return added


def differs(
    close: pl.Expr, other_close: pl.Expr, volume: pl.Expr, other_volume: pl.Expr
) -> pl.Expr:
    """True where two candles for the same day disagree beyond a paisa or a share."""
    return ((close - other_close).abs() > CLOSE_TOLERANCE) | (
        (volume - other_volume).abs() > VOLUME_TOLERANCE
    )


def _refuse_restated(new: pl.DataFrame, stored: pl.DataFrame) -> None:
    """A stored candle never changes. A different value for it means SmartAPI restated history
    (a split or bonus went ex, or the first close was provisional): stop rather than drop it."""
    both = new.join(stored, on=KEY, suffix="_stored")
    changed = both.filter(
        differs(pl.col("close"), pl.col("close_stored"), pl.col("volume"), pl.col("volume_stored"))
    )
    if not changed.is_empty():
        first = changed.row(0, named=True)
        raise SmartApiError(
            f"{changed.height} stored candles restated by SmartAPI, e.g. {first['symbol']} "
            f"{first['date']}: close {first['close_stored']} -> {first['close']}"
        )


def cross_check(data_dir: Path, broker: pl.DataFrame | None = None) -> pl.DataFrame:
    """Broker rows (stored, or the given frame) beside the bhavcopy row for the same day."""
    guard.require_years(data_dir / "prices_daily", "cross_check")
    if broker is None:
        broker = read_broker_prices(data_dir)
    days = broker["date"].unique().to_list()
    bhav = (
        scan_prices(data_dir)
        .filter(pl.col("date").is_in(days))
        .select(
            *KEY,
            *(pl.col(c).alias(f"nse_{c}") for c in ("open", "high", "low", "close", "volume")),
        )
        .collect()
    )
    joined = broker.join(bhav, on=KEY, how="inner")
    return joined.select(
        *KEY,
        "close",
        "nse_close",
        (pl.col("close") - pl.col("nse_close")).alias("close_diff"),
        ((pl.col("close") / pl.col("nse_close") - 1).abs()).alias("close_rel_diff"),
        (pl.col("volume") - pl.col("nse_volume")).alias("volume_diff"),
    ).sort(KEY)


def fetch_sessions(
    api: SmartApiClient,
    tokens: Mapping[str, str],
    symbols: Collection[str],
    sessions: Collection[date],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[pl.DataFrame, list[str]]:
    """Candles for `symbols` on `sessions`. Returns the rows and the symbols with no token."""
    start, end = min(sessions), max(sessions)
    frames, unknown = [], []
    for symbol in sorted(symbols):
        token = tokens.get(symbol)
        if token is None:
            unknown.append(symbol)
            continue
        rows = api.daily_candles(token, start, end)
        frames.append(
            candles_frame(
                rows, symbol=symbol, instrument=token, sessions=set(sessions), fetched_at=now()
            )
        )
    frame = pl.concat(frames) if frames else pl.DataFrame(schema=BROKER_SCHEMA)
    return frame, unknown
