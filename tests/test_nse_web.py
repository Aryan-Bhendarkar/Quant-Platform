"""ADR 0017: NSE website requests are paced, counted, capped, and stop on a refusal.

The pacing state is process-wide, so every test resets it. The clock and sleep are patched
through module privates on purpose: ADR 0017's limit is worthless if a caller can inject a no-op
sleep, so there is no public way to do it and these tests reach past the public surface.
"""

import csv as csv_module
import hashlib
import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from filelock import FileLock

from qp.data import nse_web as web
from qp.data.nse_web import (
    MAX_REQUESTS_PER_MINUTE,
    MAX_REQUESTS_PER_RUN,
    MIN_INTERVAL_SECONDS,
    USER_AGENT,
    NseBlockedError,
    NseBudgetError,
    NseConcurrencyError,
    ThrottledTransport,
    fetch,
    is_nse,
    nse_transport,
    raw_dir,
)

CIRCULARS = "https://www.nseindia.com/api/circulars"
ARCHIVE = "https://nsearchives.nseindia.in/content/circulars/CMTR71775.pdf"
GITHUB = "https://api.github.com/repos/marketcalls/india-index-pit-universe/commits/main"
PDF = b"%PDF-1.7\r\n" + b"x" * 4000
NOW = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)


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


@pytest.fixture(autouse=True)
def _fresh_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    state = tmp_path_factory.mktemp("throttle")
    monkeypatch.setattr(web, "_state_dir", lambda: state)
    web.reset_run_budget()
    yield
    web.reset_run_budget()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(web, "_monotonic", fake)
    monkeypatch.setattr(web, "_sleep", fake.sleep)
    monkeypatch.setattr(web, "_wall", fake)
    return fake


class FakeTransport:
    """Records calls; optionally raises a prepared error, or writes a prepared body."""

    def __init__(self, error: Exception | None = None, body: bytes = PDF) -> None:
        self.calls: list[str] = []
        self.error = error
        self.body = body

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
        destination.write_bytes(self.body)
        return (hashlib.sha256(self.body).hexdigest(), len(self.body))


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(CIRCULARS, code, "Forbidden", {}, None)  # type: ignore[arg-type]


# --- which hosts are in scope ------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        CIRCULARS,
        ARCHIVE,
        "https://nseindia.com/",
        "https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf",
        "https://www.niftyindices.com/reports/historical-data",
        "https://NSEARCHIVES.NSEINDIA.COM/content/x.csv",
        "https://www.nseindia.com./api/circulars",
        "https://someone@www.nseindia.com/api/circulars",
    ],
)
def test_nse_website_hosts_are_in_scope(url: str) -> None:
    assert is_nse(url)


@pytest.mark.parametrize(
    "url",
    [
        GITHUB,
        "https://huggingface.co/api/datasets/tejhq/indian-markets",
        # the MCP server has its own <= 1 call/second limit; pacing it at 4/min would break it
        "https://mcp.nseindia.in/bhavcopy/cm/mcp",
        "https://sub.mcp.nseindia.in/bhavcopy/cm/mcp",
        # lookalikes must not match: the host, not a substring, decides
        "https://nseindia.com.example.net/circulars",
        "https://notnseindia.com/circulars",
        "https://evil.example.net/?next=https://www.nseindia.com/api/circulars",
    ],
)
def test_other_hosts_are_not_in_scope(url: str) -> None:
    assert not is_nse(url)


def test_the_nse_transport_refuses_anything_that_is_not_an_nse_host() -> None:
    """`is_nse` is an allowlist, so it is fail-open by nature: an NSE domain we have not listed,
    or a bare IP, would pass unpaced. The dedicated transport closes that by refusing outright."""
    inner = web._NseUrllibTransport()
    for url in (GITHUB, "https://1.2.3.4/api/circulars", "https://mcp.nseindia.in/x"):
        with pytest.raises(NseBlockedError, match="not an NSE website host"):
            inner._request(url)
    assert inner._request(CIRCULARS).full_url == CIRCULARS


# --- pacing ------------------------------------------------------------------------------------


def test_the_first_request_does_not_wait(clock: FakeClock) -> None:
    inner = FakeTransport()
    ThrottledTransport(inner).get_json(CIRCULARS)
    assert clock.slept == []
    assert inner.calls == [CIRCULARS]


def test_a_back_to_back_request_waits_the_full_interval(clock: FakeClock, tmp_path: Path) -> None:
    transport = ThrottledTransport(FakeTransport())
    transport.get_json(CIRCULARS)
    transport.download(ARCHIVE, tmp_path / "circular.pdf")
    assert clock.slept == [MIN_INTERVAL_SECONDS]


def test_time_already_spent_counts_towards_the_interval(clock: FakeClock) -> None:
    transport = ThrottledTransport(FakeTransport())
    transport.get_json(CIRCULARS)
    clock.advance(10.0)  # e.g. a slow download
    transport.get_json(CIRCULARS)
    assert clock.slept == [pytest.approx(MIN_INTERVAL_SECONDS - 10.0)]


def test_no_wait_once_the_interval_has_already_passed(clock: FakeClock) -> None:
    transport = ThrottledTransport(FakeTransport())
    transport.get_json(CIRCULARS)
    clock.advance(MIN_INTERVAL_SECONDS + 1)
    transport.get_json(CIRCULARS)
    assert clock.slept == []


def test_the_paced_rate_is_the_rate_the_adr_states(clock: FakeClock, tmp_path: Path) -> None:
    """Four requests must span at least a minute of wall clock."""
    transport = ThrottledTransport(FakeTransport())
    start = clock.now
    for number in range(MAX_REQUESTS_PER_MINUTE + 1):
        transport.download(ARCHIVE, tmp_path / f"{number}.pdf")
    assert clock.now - start >= 60.0


def test_a_sleep_that_does_not_advance_the_clock_cannot_shortcut_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait is a loop on the clock, not one call to sleep, so a no-op sleeper spins instead of
    letting a request through early. This is the hole a public `sleep=` argument would have left."""
    fake = FakeClock()
    calls = {"n": 0}

    def stubborn(seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] > 3:  # the real clock would have moved; make the test terminate
            fake.now += seconds
        # otherwise: pretend to sleep without advancing time

    monkeypatch.setattr(web, "_monotonic", fake)
    monkeypatch.setattr(web, "_sleep", stubborn)
    transport = ThrottledTransport(FakeTransport())
    transport.get_json(CIRCULARS)
    transport.get_json(CIRCULARS)
    assert calls["n"] == 4, "it kept waiting until the clock really moved"


def test_non_nse_hosts_are_neither_paced_nor_counted(clock: FakeClock) -> None:
    inner = FakeTransport()
    transport = ThrottledTransport(inner)
    for _ in range(50):
        transport.get_json(GITHUB)
    assert clock.slept == []
    assert web.requests_made() == 0
    assert len(inner.calls) == 50


# --- the per-run budget ------------------------------------------------------------------------


def test_the_run_budget_stops_the_loop_before_sending(clock: FakeClock, tmp_path: Path) -> None:
    web.reset_run_budget(3)
    inner = FakeTransport()
    transport = ThrottledTransport(inner)
    for number in range(3):
        transport.download(ARCHIVE, tmp_path / f"{number}.pdf")
    assert web.requests_made() == 3
    assert web.requests_left() == 0
    with pytest.raises(NseBudgetError, match="already made in this run"):
        transport.get_json(CIRCULARS)
    assert len(inner.calls) == 3, "the refused request must not reach the network"


def test_the_budget_is_per_run_not_per_transport(clock: FakeClock, tmp_path: Path) -> None:
    """A per-instance counter would let two loops in two functions hit NSE at full speed while
    each believed it was inside the budget."""
    web.reset_run_budget(2)
    first = ThrottledTransport(FakeTransport())
    first.download(ARCHIVE, tmp_path / "a.pdf")
    second = ThrottledTransport(FakeTransport())  # a second wrapper must not reset anything
    second.download(ARCHIVE, tmp_path / "b.pdf")
    assert web.requests_left() == 0
    with pytest.raises(NseBudgetError):
        ThrottledTransport(FakeTransport()).get_json(CIRCULARS)
    assert clock.slept == [MIN_INTERVAL_SECONDS], "the second wrapper still waited its turn"


def test_the_shared_transport_is_one_object() -> None:
    """`nse_transport()` in a loop must not mint a fresh un-paced transport each time."""
    assert nse_transport() is nse_transport()


def test_the_run_budget_cannot_be_raised_past_the_adr() -> None:
    with pytest.raises(ValueError, match="needs a new ADR"):
        web.reset_run_budget(MAX_REQUESTS_PER_RUN + 1)
    with pytest.raises(ValueError, match="outside"):
        web.reset_run_budget(0)


def test_a_lowered_budget_is_allowed() -> None:
    web.reset_run_budget(5)
    assert web.requests_left() == 5


def test_the_rate_cannot_be_widened_at_a_call_site() -> None:
    """There is no public way to pass a faster interval, a larger budget, or a fake clock."""
    with pytest.raises(TypeError):
        ThrottledTransport(FakeTransport(), sleep=lambda _: None)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ThrottledTransport(FakeTransport(), min_interval_seconds=0)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ThrottledTransport(FakeTransport(), max_requests=10_000)  # type: ignore[call-arg]


# --- one at a time -----------------------------------------------------------------------------


def test_an_overlapping_request_raises_instead_of_queueing(clock: FakeClock) -> None:
    """ADR 0017 clause 2. A docstring is not an enforcement point, so overlap is refused."""

    class Reentrant:
        def get_json(self, url: str) -> Any:
            return ThrottledTransport(FakeTransport()).get_json(CIRCULARS)

        def download(self, url: str, destination: Path) -> tuple[str, int]:
            raise NotImplementedError

    with pytest.raises(NseConcurrencyError, match="already in flight"):
        ThrottledTransport(Reentrant()).get_json(CIRCULARS)


def test_the_slot_is_released_after_a_failure(clock: FakeClock) -> None:
    transport = ThrottledTransport(FakeTransport(http_error(500)))
    with pytest.raises(urllib.error.HTTPError):
        transport.get_json(CIRCULARS)
    clock.advance(MIN_INTERVAL_SECONDS)
    ThrottledTransport(FakeTransport()).get_json(CIRCULARS)  # would deadlock if still held


# --- a refusal is a stop -----------------------------------------------------------------------


@pytest.mark.parametrize("code", [401, 403, 429, 451])
def test_a_refusal_becomes_a_stop(clock: FakeClock, code: int) -> None:
    with pytest.raises(NseBlockedError, match="do not retry"):
        ThrottledTransport(FakeTransport(http_error(code))).get_json(CIRCULARS)


def test_a_refused_download_is_also_a_stop(clock: FakeClock, tmp_path: Path) -> None:
    with pytest.raises(NseBlockedError):
        ThrottledTransport(FakeTransport(http_error(403))).download(ARCHIVE, tmp_path / "x.pdf")


def test_a_server_fault_is_not_dressed_up_as_a_block(clock: FakeClock) -> None:
    """A 500 is transient and stays an HTTPError; only a refusal is an NseBlockedError."""
    with pytest.raises(urllib.error.HTTPError) as caught:
        ThrottledTransport(FakeTransport(http_error(500))).get_json(CIRCULARS)
    assert not isinstance(caught.value, NseBlockedError)


def test_a_non_nse_refusal_is_left_alone(clock: FakeClock) -> None:
    with pytest.raises(urllib.error.HTTPError) as caught:
        ThrottledTransport(FakeTransport(http_error(403))).get_json(GITHUB)
    assert not isinstance(caught.value, NseBlockedError)


def test_a_blocked_request_still_counted_against_the_budget(clock: FakeClock) -> None:
    """A refusal must not be a free retry: it spent a request."""
    with pytest.raises(NseBlockedError):
        ThrottledTransport(FakeTransport(http_error(429))).get_json(CIRCULARS)
    assert web.requests_made() == 1


def test_html_served_with_status_200_is_a_block_not_a_pdf(clock: FakeClock, tmp_path: Path) -> None:
    """NSE serves its interstitial and not-found pages as HTML with status 200. Trusting the
    status would file a 1 KB block page as a circular and keep going."""
    page = b"<html><body>Resource not found</body></html>"
    with pytest.raises(NseBlockedError, match="below"):
        ThrottledTransport(FakeTransport(body=page)).download(ARCHIVE, tmp_path / "x.pdf")


def test_a_big_html_body_is_caught_by_the_magic_bytes(clock: FakeClock, tmp_path: Path) -> None:
    page = b"<!DOCTYPE html>" + b" " * 9000
    with pytest.raises(NseBlockedError, match="does not begin with"):
        ThrottledTransport(FakeTransport(body=page)).download(ARCHIVE, tmp_path / "x.pdf")


def test_an_empty_body_is_a_block(clock: FakeClock, tmp_path: Path) -> None:
    with pytest.raises(NseBlockedError, match="0 bytes"):
        ThrottledTransport(FakeTransport(body=b"")).download(ARCHIVE, tmp_path / "x.pdf")


def test_a_real_pdf_passes(clock: FakeClock, tmp_path: Path) -> None:
    digest, size = ThrottledTransport(FakeTransport()).download(ARCHIVE, tmp_path / "x.pdf")
    assert size == len(PDF)
    assert len(digest) == 64


def test_json_that_does_not_parse_is_a_block(clock: FakeClock) -> None:
    error = json.JSONDecodeError("Expecting value", "<html>", 0)
    with pytest.raises(NseBlockedError, match="not JSON"):
        ThrottledTransport(FakeTransport(error)).get_json(CIRCULARS)


def test_a_redirect_is_refused_rather_than_followed() -> None:
    """Following a redirect leaves the host check behind: an NSE URL could redirect to a captcha
    host, and urllib would follow an https -> http downgrade."""
    handler = web._NoRedirects()
    request = urllib.request.Request(CIRCULARS)
    with pytest.raises(NseBlockedError, match="redirect"):
        handler.redirect_request(request, None, 302, "Found", {}, "http://elsewhere.example/x")


def test_the_nse_transport_refuses_redirects_by_construction() -> None:
    assert web._NseUrllibTransport.opener is not None
    handlers = web._NseUrllibTransport.opener.handlers
    assert any(isinstance(h, web._NoRedirects) for h in handlers)


# --- identity ----------------------------------------------------------------------------------


def test_the_shared_transport_identifies_honestly() -> None:
    agent = web._NseUrllibTransport.headers["User-Agent"]
    assert agent == USER_AGENT
    assert agent.startswith("qp-data/")
    for browser in ("Mozilla", "Chrome", "Safari", "AppleWebKit", "Edg/"):
        assert browser not in agent, "ADR 0017 clause 5 forbids impersonating a browser"


def test_the_user_agent_carries_our_real_version() -> None:
    assert f"qp-data/{version('qp')}" in USER_AGENT


# --- caching (clause 4) ------------------------------------------------------------------------


def test_downloads_are_cached_outside_the_repo(tmp_path: Path) -> None:
    assert raw_dir(tmp_path) == tmp_path / "raw" / "nse"


def test_a_file_we_hold_is_not_requested_again(clock: FakeClock, tmp_path: Path) -> None:
    inner = FakeTransport()
    transport = ThrottledTransport(inner)
    first = fetch(transport, ARCHIVE, tmp_path, now=NOW)
    second = fetch(transport, ARCHIVE, tmp_path, now=NOW)
    assert first == second == raw_dir(tmp_path) / "CMTR71775.pdf"
    assert inner.calls == [ARCHIVE], "the second call must not touch the network"
    assert web.requests_made() == 1


def test_every_download_leaves_an_audit_row(clock: FakeClock, tmp_path: Path) -> None:
    transport = ThrottledTransport(FakeTransport())
    fetch(transport, ARCHIVE, tmp_path, now=NOW)
    rows = list(
        csv_module.DictReader(web.manifest_path(tmp_path).read_text(encoding="utf-8").splitlines())
    )
    assert len(rows) == 1
    assert rows[0]["path"] == "CMTR71775.pdf"
    assert rows[0]["url"] == ARCHIVE
    assert rows[0]["bytes"] == str(len(PDF))
    assert len(rows[0]["sha256"]) == 64
    assert rows[0]["retrieved_at"].startswith("2026-12-12")


def test_a_blocked_fetch_leaves_nothing_behind(clock: FakeClock, tmp_path: Path) -> None:
    transport = ThrottledTransport(FakeTransport(body=b"<html>no</html>"))
    with pytest.raises(NseBlockedError):
        fetch(transport, ARCHIVE, tmp_path, now=NOW)
    assert list(raw_dir(tmp_path).iterdir()) == []
    assert not web.manifest_path(tmp_path).exists()


def test_cached_reports_what_we_hold_without_a_request(clock: FakeClock, tmp_path: Path) -> None:
    assert web.cached(tmp_path, "CMTR71775.pdf") is None
    fetch(ThrottledTransport(FakeTransport()), ARCHIVE, tmp_path, now=NOW)
    assert web.cached(tmp_path, "CMTR71775.pdf") is not None
    assert web.requests_made() == 1


def test_a_url_with_no_file_name_needs_one_given(clock: FakeClock, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="pass name="):
        fetch(ThrottledTransport(FakeTransport()), "https://www.nseindia.com/", tmp_path)


@pytest.mark.parametrize(
    "name",
    [
        "../../escape.pdf",
        "..\\..\\escape.pdf",  # a check for "/" alone misses this, and the cache is on Windows
        "..",
        ".",
        "sub/dir.pdf",
        "C:escape.pdf",
        ".hidden",
        "x" * 200,
        "manifest_nse.csv",  # would overwrite the cache's own audit log
        "MANIFEST_NSE.CSV",  # Windows compares names case-insensitively
        "CMTR71775.pdf.part",  # would collide with an in-flight download
        "manifest_nse.csv.",  # Windows strips the trailing dot, so this IS the manifest
        "CMTR71775.pdf ",  # and a trailing space
        "NUL.pdf",  # Windows resolves this to a device, not a file
        "con",
        "COM1.pdf",
    ],
)
def test_a_given_name_cannot_escape_the_cache_folder(
    clock: FakeClock, tmp_path: Path, name: str
) -> None:
    """`name` is usually NSE's own `circFilename`: a value out of a remote JSON document, used as
    a path. It gets an allowlisted shape, not a search for separators."""
    inner = FakeTransport()
    with pytest.raises(ValueError, match=r"refusing|file name"):
        fetch(ThrottledTransport(inner), ARCHIVE, tmp_path, name=name)
    assert inner.calls == [], "nothing should have been requested"
    assert not (tmp_path / "raw").exists() or list(raw_dir(tmp_path).iterdir()) == []


def test_an_ordinary_circular_name_is_accepted(clock: FakeClock, tmp_path: Path) -> None:
    filed = fetch(
        ThrottledTransport(FakeTransport()), ARCHIVE, tmp_path, name="CMTR71775.pdf", now=NOW
    )
    assert filed == raw_dir(tmp_path) / "CMTR71775.pdf"
    assert filed.parent.resolve() == raw_dir(tmp_path).resolve()


# --- clause 3: this module is the only route ---------------------------------------------------

# Modules allowed to name an NSE host. Everything here except the two owners of a rate limit
# must still hold no HTTP client of its own: it names a URL, and `nse_web` does the fetching.
RATE_LIMIT_OWNERS = {
    Path("src/qp/data/nse_web.py"),  # the website throttle itself
    Path("src/qp/data/nse_mcp.py"),  # the MCP server, its own <= 1 call/second limit
}
MAY_NAME_A_HOST = RATE_LIMIT_OWNERS | {
    Path("src/qp/data/announcements.py"),  # holds the feed URL; fetches only via nse_web
    Path("src/qp/data/price_bands.py"),  # holds the list URL; fetches only via nse_web
    Path("src/qp/data/nse_files.py"),  # holds the archive URL; fetches only via nse_web
    Path("src/qp/data/nse_circulars.py"),  # holds the index URL; fetches only via nse_web
}
# A URL, or a string that starts with a host name. Prose such as "open nseindia.com" is not a route.
NSE_ROUTE = re.compile(r"""(https?://|["'])[\w.-]*(nseindia|niftyindices)\.(com|in)\b""")
HTTP_CLIENTS = ("urllib.request", "import httpx", "import requests", "aiohttp")


def _modules() -> list[tuple[Path, str]]:
    root = Path(__file__).resolve().parents[1]
    found = []
    for folder in ("src", "pipelines", "scripts", "research"):
        if not (root / folder).is_dir():
            continue
        for file in sorted((root / folder).rglob("*.py")):
            found.append((file.relative_to(root), file.read_text(encoding="utf-8")))
    return found


@pytest.mark.leakage
def test_no_unexpected_module_names_an_nse_host() -> None:
    """ADR 0017 clause 3. A tripwire, not a guarantee: a split string or a host read from
    configuration would pass it. If this fails, route the request through
    `qp.data.nse_web.nse_transport()` instead of adding to the allowlist."""
    offenders = [
        str(path)
        for path, text in _modules()
        if path not in MAY_NAME_A_HOST and NSE_ROUTE.search(text)
    ]
    assert offenders == [], (
        f"these modules name an NSE host directly: {offenders}. Every NSE website request goes "
        "through qp.data.nse_web.nse_transport() (ADR 0017 clause 3)."
    )


@pytest.mark.leakage
def test_a_module_that_names_an_nse_host_holds_no_http_client_of_its_own() -> None:
    """What makes the allowlist mean something. A module may name an NSE URL, but if it also
    carries its own HTTP client then adding it to the allowlist opened a second, unpaced route —
    which is exactly what clause 3 forbids. Only the two rate-limit owners may do both."""
    offenders = []
    for path, text in _modules():
        if path in RATE_LIMIT_OWNERS or path not in MAY_NAME_A_HOST:
            continue
        if used := [client for client in HTTP_CLIENTS if client in text]:
            offenders.append(f"{path} uses {used}")
    assert offenders == [], (
        f"these allowlisted modules carry their own HTTP client: {offenders}. They must take a "
        "transport from qp.data.nse_web instead, or they are a second unpaced route."
    )


# --- across commands ---------------------------------------------------------------------------


def test_a_new_command_waits_for_the_previous_ones_last_request(clock: FakeClock) -> None:
    ThrottledTransport(FakeTransport()).get_json(CIRCULARS)
    web.reset_run_budget()  # what a new process looks like: no in-memory history
    clock.advance(5.0)
    ThrottledTransport(FakeTransport()).get_json(CIRCULARS)
    assert clock.slept == [pytest.approx(MIN_INTERVAL_SECONDS - 5.0)]


def test_two_commands_cannot_request_at_the_same_time(clock: FakeClock) -> None:
    other = FileLock(web._state_dir() / "lock")
    inner = FakeTransport()
    with other, pytest.raises(NseConcurrencyError, match="another command"):
        ThrottledTransport(inner).get_json(CIRCULARS)
    assert inner.calls == []
    ThrottledTransport(inner).get_json(CIRCULARS)  # the in-process slot was not left held


@pytest.mark.parametrize(
    "text",
    ['URL = "https://www.nseindia.com/api/x"', "host = 'nsearchives.nseindia.in'"],
)
def test_the_route_tripwire_catches_urls_and_host_strings(text: str) -> None:
    assert NSE_ROUTE.search(text)


@pytest.mark.parametrize(
    "text", ["Open nseindia.com, then All Reports", 'NIFTYINDICES = "niftyindices_manual"']
)
def test_the_route_tripwire_ignores_prose(text: str) -> None:
    assert not NSE_ROUTE.search(text)
