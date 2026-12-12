"""The only permitted route to NSE and NSE Indices websites (ADR 0017).

ADR 0017 allows automated requests to NSE's own sites at a polite rate: at most
`MAX_REQUESTS_PER_MINUTE` requests, one at a time, never concurrently, with every file cached so
it is never fetched twice. This module is where that rate lives. No other module may call
`urllib`, `httpx` or a browser tool against an NSE host, and `tests/test_nse_web.py` checks that.

`ThrottledTransport` wraps any `qp.data.third_party.Transport` and:

- sleeps until at least `min_interval_seconds` has passed since the previous NSE request;
- counts requests and refuses to exceed `max_requests` in one run, so a loop with a bad exit
  condition stops instead of hammering;
- turns a refusal (HTTP 401, 403, 429, or a redirect to a captcha) into `NseBlockedError`, which
  callers must not catch and retry: a block is a stop, and the session reports it to the owner;
- leaves non-NSE hosts alone, so the same wrapper can sit in front of a transport that also talks
  to GitHub or Hugging Face without slowing those down.

The clock and sleep are injected so tests never wait.
"""

import time
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar, Final
from urllib.parse import urlsplit

from qp.data.third_party import Transport, UrllibTransport

# ADR 0017 clause 2. A change to these needs a new ADR, not an argument in a function.
MAX_REQUESTS_PER_MINUTE: Final = 4
MIN_INTERVAL_SECONDS: Final = 60.0 / MAX_REQUESTS_PER_MINUTE
MAX_REQUESTS_PER_RUN: Final = 60

# ADR 0017 clause 1. Note the two TLDs: the circular index is served from nseindia.com but its
# file links point at nsearchives.nseindia.in.
NSE_DOMAINS: Final = frozenset({"nseindia.com", "nseindia.in", "niftyindices.com"})

# NSE's official MCP server is a different service under the same domain, with its own documented
# limit of <= 1 call per second (ADR 0017 leaves it unchanged, `qp.data.nse_mcp` implements it).
# Pacing it at 4 requests a minute would break it, so it is not an ADR 0017 host.
NOT_WEBSITE_HOSTS: Final = frozenset({"mcp.nseindia.in"})

# ADR 0017 clause 5: one stable, honest identity. Never a browser's.
USER_AGENT: Final = "qp-data/1.0 (personal research; low rate)"

# ADR 0017 clause 6.
BLOCKED_STATUSES: Final = frozenset({401, 403, 429, 451})

RAW_SUBDIR: Final = "nse"


class NseBlockedError(Exception):
    """NSE refused the request. Do not retry, back off or change headers: stop and tell the owner.

    Raised for HTTP 401, 403, 429 and 451. Callers may let it propagate or add context, but must
    not treat it as transient (ADR 0017 clause 6).
    """


class NseBudgetError(Exception):
    """This run has already made `max_requests` NSE requests; nothing further was sent."""


def is_nse(url: str) -> bool:
    """True for an NSE or NSE Indices *website* host, including subdomains; False for the MCP
    server, which has its own limit. Matches on the host only, so a lookalike such as
    `nseindia.com.example.net` does not match."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in NOT_WEBSITE_HOSTS:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in NSE_DOMAINS)


def raw_dir(data_dir: Path) -> Path:
    """Where NSE downloads are cached (ADR 0017 clause 4)."""
    return data_dir / "raw" / RAW_SUBDIR


class ThrottledTransport:
    """A `Transport` that paces NSE requests. Not thread-safe by design: ADR 0017 requires one
    request at a time, and a lock here would quietly make concurrent use look permitted."""

    def __init__(
        self,
        inner: Transport,
        *,
        min_interval_seconds: float = MIN_INTERVAL_SECONDS,
        max_requests: int = MAX_REQUESTS_PER_RUN,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if min_interval_seconds < MIN_INTERVAL_SECONDS:
            raise ValueError(
                f"min_interval_seconds={min_interval_seconds} is faster than ADR 0017's "
                f"{MIN_INTERVAL_SECONDS} s ({MAX_REQUESTS_PER_MINUTE} requests/minute); "
                "changing the budget needs a new ADR"
            )
        if max_requests > MAX_REQUESTS_PER_RUN:
            raise ValueError(
                f"max_requests={max_requests} is above ADR 0017's {MAX_REQUESTS_PER_RUN} "
                "NSE requests per run"
            )
        self._inner = inner
        self._min_interval = min_interval_seconds
        self._max_requests = max_requests
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self.requests_made = 0

    @property
    def requests_left(self) -> int:
        return self._max_requests - self.requests_made

    def _before(self, url: str) -> None:
        if not is_nse(url):
            return
        if self.requests_made >= self._max_requests:
            raise NseBudgetError(
                f"{self._max_requests} NSE requests already made in this run; stopping before "
                f"{url} (ADR 0017 clause 2). Split the work across runs."
            )
        now = self._clock()
        if self._last is not None:
            waited = now - self._last
            if waited < self._min_interval:
                self._sleep(self._min_interval - waited)
        self._last = self._clock()
        self.requests_made += 1

    def _blocked(self, url: str, error: urllib.error.HTTPError) -> NseBlockedError:
        return NseBlockedError(
            f"NSE refused {url} with HTTP {error.code} {error.reason}. Stop: do not retry, "
            "back off or change headers (ADR 0017 clause 6). Report it under 'Blocked' in "
            "docs/HANDOFF.md and let the owner download the file by hand."
        )

    def get_json(self, url: str) -> Any:
        self._before(url)
        try:
            return self._inner.get_json(url)
        except urllib.error.HTTPError as error:
            if is_nse(url) and error.code in BLOCKED_STATUSES:
                raise self._blocked(url, error) from error
            raise

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self._before(url)
        try:
            return self._inner.download(url, destination)
        except urllib.error.HTTPError as error:
            if is_nse(url) and error.code in BLOCKED_STATUSES:
                raise self._blocked(url, error) from error
            raise


class _NseUrllibTransport(UrllibTransport):
    """`UrllibTransport` with ADR 0017's honest identity. Never a browser's User-Agent."""

    headers: ClassVar[dict[str, str]] = {"User-Agent": USER_AGENT}


def nse_transport(
    *,
    max_requests: int = MAX_REQUESTS_PER_RUN,
    min_interval_seconds: float = MIN_INTERVAL_SECONDS,
) -> ThrottledTransport:
    """The transport every NSE caller should use. Callers never build their own."""
    return ThrottledTransport(
        _NseUrllibTransport(),
        min_interval_seconds=min_interval_seconds,
        max_requests=max_requests,
    )
