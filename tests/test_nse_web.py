"""ADR 0017: NSE website requests are paced, counted, capped, and stop on a refusal."""

import urllib.error
from pathlib import Path
from typing import Any

import pytest

from qp.data.nse_web import (
    MAX_REQUESTS_PER_MINUTE,
    MAX_REQUESTS_PER_RUN,
    MIN_INTERVAL_SECONDS,
    USER_AGENT,
    NseBlockedError,
    NseBudgetError,
    ThrottledTransport,
    _NseUrllibTransport,
    is_nse,
    nse_transport,
    raw_dir,
)

CIRCULARS = "https://www.nseindia.com/api/circulars"
ARCHIVE = "https://nsearchives.nseindia.in/content/circulars/CMTR71775.pdf"
GITHUB = "https://api.github.com/repos/marketcalls/india-index-pit-universe/commits/main"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTransport:
    """Records calls; optionally raises a prepared HTTPError on the nth call."""

    def __init__(self, error: urllib.error.HTTPError | None = None) -> None:
        self.calls: list[str] = []
        self.error = error

    def _maybe_raise(self, url: str) -> None:
        self.calls.append(url)
        if self.error is not None:
            raise self.error

    def get_json(self, url: str) -> Any:
        self._maybe_raise(url)
        return {"data": []}

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self._maybe_raise(url)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"%PDF-1.7")
        return ("0" * 64, 8)


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(CIRCULARS, code, "Forbidden", {}, None)  # type: ignore[arg-type]


def throttled(inner: FakeTransport, clock: FakeClock, **kwargs: Any) -> ThrottledTransport:
    return ThrottledTransport(inner, clock=clock, sleep=clock.sleep, **kwargs)


# --- which hosts are in scope ------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        CIRCULARS,
        ARCHIVE,
        "https://nseindia.com/",
        "https://www.niftyindices.com/reports/historical-data",
        "https://NSEARCHIVES.NSEINDIA.COM/content/x.csv",
        "https://www.nseindia.com./api/circulars",
    ],
)
def test_nse_website_hosts_are_in_scope(url: str) -> None:
    assert is_nse(url)


@pytest.mark.parametrize(
    "url",
    [
        GITHUB,
        "https://huggingface.co/api/datasets/tejhq/indian-markets",
        "https://www.angelone.in/brokerage-calculator",
        # the MCP server has its own <= 1 call/second limit; pacing it at 4/min would break it
        "https://mcp.nseindia.in/bhavcopy/cm/mcp",
        # lookalikes must not match: the host, not a substring, decides
        "https://nseindia.com.example.net/circulars",
        "https://notnseindia.com/circulars",
        "https://evil.example.net/?next=https://www.nseindia.com/api/circulars",
    ],
)
def test_other_hosts_are_not_in_scope(url: str) -> None:
    assert not is_nse(url)


# --- pacing ------------------------------------------------------------------------------------


def test_the_first_request_does_not_wait() -> None:
    clock, inner = FakeClock(), FakeTransport()
    throttled(inner, clock).get_json(CIRCULARS)
    assert clock.slept == []
    assert inner.calls == [CIRCULARS]


def test_a_back_to_back_request_waits_the_full_interval(tmp_path: Path) -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock)
    transport.get_json(CIRCULARS)
    transport.download(ARCHIVE, tmp_path / "circular.pdf")
    assert clock.slept == [MIN_INTERVAL_SECONDS]


def test_time_already_spent_counts_towards_the_interval() -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock)
    transport.get_json(CIRCULARS)
    clock.advance(10.0)  # e.g. a slow download
    transport.get_json(CIRCULARS)
    assert clock.slept == [pytest.approx(MIN_INTERVAL_SECONDS - 10.0)]


def test_no_wait_once_the_interval_has_already_passed() -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock)
    transport.get_json(CIRCULARS)
    clock.advance(MIN_INTERVAL_SECONDS + 1)
    transport.get_json(CIRCULARS)
    assert clock.slept == []


def test_the_paced_rate_is_the_rate_the_adr_states(tmp_path: Path) -> None:
    """Four requests must span at least a minute of wall clock."""
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock)
    start = clock.now
    for number in range(MAX_REQUESTS_PER_MINUTE + 1):
        transport.download(ARCHIVE, tmp_path / f"{number}.pdf")
    assert clock.now - start >= 60.0


def test_non_nse_hosts_are_neither_paced_nor_counted() -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock)
    for _ in range(50):
        transport.get_json(GITHUB)
    assert clock.slept == []
    assert transport.requests_made == 0
    assert len(inner.calls) == 50


# --- the per-run budget ------------------------------------------------------------------------


def test_the_run_budget_stops_the_loop_before_sending(tmp_path: Path) -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock, max_requests=3)
    for number in range(3):
        transport.download(ARCHIVE, tmp_path / f"{number}.pdf")
    assert transport.requests_made == 3
    assert transport.requests_left == 0
    with pytest.raises(NseBudgetError, match="already made in this run"):
        transport.get_json(CIRCULARS)
    assert len(inner.calls) == 3, "the refused request must not reach the network"


def test_a_budget_above_the_adr_is_refused() -> None:
    with pytest.raises(ValueError, match="per run"):
        ThrottledTransport(FakeTransport(), max_requests=MAX_REQUESTS_PER_RUN + 1)


def test_a_rate_faster_than_the_adr_is_refused() -> None:
    with pytest.raises(ValueError, match="needs a new ADR"):
        ThrottledTransport(FakeTransport(), min_interval_seconds=MIN_INTERVAL_SECONDS - 0.001)


def test_a_slower_rate_is_allowed() -> None:
    clock, inner = FakeClock(), FakeTransport()
    transport = throttled(inner, clock, min_interval_seconds=30.0)
    transport.get_json(CIRCULARS)
    transport.get_json(CIRCULARS)
    assert clock.slept == [30.0]


# --- a refusal is a stop -----------------------------------------------------------------------


@pytest.mark.parametrize("code", [401, 403, 429, 451])
def test_a_refusal_becomes_a_stop(code: int) -> None:
    clock, inner = FakeClock(), FakeTransport(http_error(code))
    with pytest.raises(NseBlockedError, match="do not retry"):
        throttled(inner, clock).get_json(CIRCULARS)


def test_a_refused_download_is_also_a_stop(tmp_path: Path) -> None:
    clock, inner = FakeClock(), FakeTransport(http_error(403))
    with pytest.raises(NseBlockedError):
        throttled(inner, clock).download(ARCHIVE, tmp_path / "x.pdf")


def test_a_server_fault_is_not_dressed_up_as_a_block() -> None:
    """A 500 is transient and stays an HTTPError; only a refusal is an NseBlockedError."""
    clock, inner = FakeClock(), FakeTransport(http_error(500))
    with pytest.raises(urllib.error.HTTPError) as caught:
        throttled(inner, clock).get_json(CIRCULARS)
    assert not isinstance(caught.value, NseBlockedError)


def test_a_non_nse_refusal_is_left_alone() -> None:
    clock, inner = FakeClock(), FakeTransport(http_error(403))
    with pytest.raises(urllib.error.HTTPError) as caught:
        throttled(inner, clock).get_json(GITHUB)
    assert not isinstance(caught.value, NseBlockedError)


def test_a_blocked_request_still_counted_against_the_budget() -> None:
    """A refusal must not be a free retry: it spent a request."""
    clock, inner = FakeClock(), FakeTransport(http_error(429))
    transport = throttled(inner, clock)
    with pytest.raises(NseBlockedError):
        transport.get_json(CIRCULARS)
    assert transport.requests_made == 1


# --- identity and caching ----------------------------------------------------------------------


def test_the_shared_transport_identifies_honestly() -> None:
    agent = _NseUrllibTransport.headers["User-Agent"]
    assert agent == USER_AGENT
    assert "qp-data" in agent
    for browser in ("Mozilla", "Chrome", "Safari", "AppleWebKit", "Edg/"):
        assert browser not in agent, "ADR 0017 clause 5 forbids impersonating a browser"


def test_the_shared_transport_starts_inside_the_adr_budget() -> None:
    transport = nse_transport()
    assert transport.requests_left == MAX_REQUESTS_PER_RUN


def test_downloads_are_cached_outside_the_repo(tmp_path: Path) -> None:
    assert raw_dir(tmp_path) == tmp_path / "raw" / "nse"


# --- clause 3: this module is the only route ---------------------------------------------------

ALLOWED = {
    Path("src/qp/data/nse_web.py"),  # the throttle itself
    Path("src/qp/data/nse_mcp.py"),  # the MCP server, its own <= 1 call/second limit
}


def test_no_other_module_names_an_nse_host() -> None:
    """ADR 0017 clause 3. A new NSE URL anywhere else fails here: route it through nse_web."""
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for folder in ("src", "pipelines"):
        for file in sorted((root / folder).rglob("*.py")):
            relative = file.relative_to(root)
            if relative in ALLOWED:
                continue
            text = file.read_text(encoding="utf-8")
            if "nseindia" in text or "niftyindices" in text:
                offenders.append(str(relative))
    assert offenders == [], (
        f"these modules name an NSE host directly: {offenders}. Every NSE website request goes "
        "through qp.data.nse_web.nse_transport() (ADR 0017 clause 3)."
    )
