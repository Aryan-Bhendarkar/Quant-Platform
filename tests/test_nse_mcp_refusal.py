"""A refusal from the NSE MCP server is a stop, within a run and across runs (P0-25, ADR 0023).

No network: every client takes an injected transport.
"""

import http.client
import json
import threading
import urllib.error
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

from pipelines.daily import RunContext, run_daily
from pipelines.steps import default_steps
from qp.cli import app
from qp.data import nse_mcp, nse_web, verify
from qp.data.calendar import IST
from qp.data.nse_mcp import NseMcp, NseMcpBlockedError, NseMcpError, check_closes
from test_nse_mcp import SESSION, TODAY, Transport, client, envelope, recorded, seed

STATE = "state/nse_mcp_refusal.json"
FLAG = "nse_mcp_blocked.txt"
REFUSALS = [401, 403, 429, 451]


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(nse_mcp.URL, code, "no", Message(), None)


class Refusing:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def __call__(self, url: str, body: dict[str, Any]) -> Any:
        self.calls += 1
        raise self.error


def mcp(data_dir: Path, transport: Callable[[str, dict[str, Any]], Any]) -> NseMcp:
    return NseMcp(None, data_dir=data_dir, transport=transport, sleep=lambda _: None)


def next_process() -> None:
    nse_mcp.forget_refusal_in_memory()


def refuse(data_dir: Path, code: int = 403) -> None:
    with pytest.raises(NseMcpBlockedError):
        mcp(data_dir, Refusing(http_error(code))).market_breadth(SESSION)
    next_process()


# --- the client --------------------------------------------------------------------------------


@pytest.mark.parametrize("code", REFUSALS)
def test_a_refusal_sends_exactly_one_request_and_is_recorded(tmp_path: Path, code: int) -> None:
    transport = Refusing(http_error(code))
    sleeps: list[float] = []
    api = NseMcp(None, data_dir=tmp_path, transport=transport, sleep=sleeps.append)
    with pytest.raises(NseMcpBlockedError, match=f"HTTP {code}.*nse-mcp-clear"):
        api.market_breadth(SESSION)
    assert transport.calls == 1
    assert not set(sleeps) & set(nse_mcp.RETRY_WAITS)
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert (record["host"], record["status"]) == (nse_web.MCP_HOST, code)
    assert (tmp_path / FLAG).exists()


def test_nothing_more_is_sent_in_the_same_run_or_the_next(tmp_path: Path) -> None:
    transport = Refusing(http_error(429))
    api = mcp(tmp_path, transport)
    for _ in range(3):
        with pytest.raises(NseMcpBlockedError):
            api.market_breadth(SESSION)
    for other in (mcp(tmp_path, transport), NseMcp(None, transport=transport)):  # same process
        with pytest.raises(NseMcpBlockedError):
            other.market_mood(SESSION)
    next_process()
    with pytest.raises(NseMcpBlockedError, match="nse-mcp-clear"):
        mcp(tmp_path, transport).market_breadth(SESSION)
    assert transport.calls == 1
    assert api.requests == 1


def test_the_data_folder_defaults_to_qp_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    with pytest.raises(NseMcpBlockedError):
        NseMcp(None, transport=Refusing(http_error(403))).market_breadth(SESSION)
    assert (tmp_path / STATE).exists()


@pytest.mark.parametrize(
    "error",
    [http_error(500), http_error(503), TimeoutError(), http.client.IncompleteRead(b"")],
)
def test_other_failures_are_still_retried_and_record_nothing(
    tmp_path: Path, error: Exception
) -> None:
    transport = Refusing(error)
    with pytest.raises(NseMcpError, match="unreachable") as caught:
        mcp(tmp_path, transport).market_breadth(SESSION)
    assert not isinstance(caught.value, NseMcpBlockedError)
    assert transport.calls == 1 + len(nse_mcp.RETRY_WAITS)
    assert nse_mcp.block_reason(tmp_path) is None


def test_a_refusal_on_a_retry_stops_the_retries(tmp_path: Path) -> None:
    errors = [http_error(500), http_error(403), http_error(500)]
    sent: list[int] = []

    def transport(url: str, body: dict[str, Any]) -> Any:
        sent.append(1)
        raise errors[len(sent) - 1]

    with pytest.raises(NseMcpBlockedError):
        mcp(tmp_path, transport).market_breadth(SESSION)
    assert len(sent) == 2


def test_the_mcp_and_website_records_are_separate(tmp_path: Path) -> None:
    refuse(tmp_path)
    assert nse_web.block_reason(tmp_path) is None
    assert nse_web.clear_block(tmp_path) is False
    assert nse_mcp.block_reason(tmp_path) is not None
    nse_mcp.clear_block(tmp_path)
    nse_web.record_block(tmp_path, "website refused", "2030-01-01T00:00:00+00:00")
    assert nse_mcp.block_reason(tmp_path) is None


@pytest.mark.parametrize("content", ["", "{broken", "[]", "{}", '{"refused_at": "soon"}'])
def test_an_unreadable_record_counts_as_blocked(tmp_path: Path, content: str) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / STATE).write_text(content, encoding="utf-8")
    transport = Refusing(OSError("must not be called"))
    with pytest.raises(NseMcpBlockedError, match="unreadable"):
        mcp(tmp_path, transport).market_breadth(SESSION)
    assert transport.calls == 0


def test_a_flag_found_alone_blocks(tmp_path: Path) -> None:
    (tmp_path / FLAG).write_text("", encoding="utf-8")
    assert nse_mcp.block_reason(tmp_path) is not None
    assert nse_mcp.clear_block(tmp_path) is True
    assert nse_mcp.block_reason(tmp_path) is None


def test_the_flag_is_written_when_the_record_cannot_be(tmp_path: Path) -> None:
    (tmp_path / "state").write_text("a file where the folder should be", encoding="utf-8")
    refuse(tmp_path)
    assert (tmp_path / FLAG).exists()
    assert nse_mcp.block_reason(tmp_path) is not None


def test_a_record_that_cannot_be_written_at_all_is_reported_loudly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data_dir = tmp_path / "data"
    data_dir.write_text("not a folder", encoding="utf-8")
    transport = Refusing(http_error(403))
    with pytest.raises(nse_web.NseRecordError, match="NOT recorded"):
        mcp(data_dir, transport).market_breadth(SESSION)
    assert "NOT recorded" in caplog.text
    with pytest.raises(NseMcpBlockedError):  # still held for this run
        mcp(data_dir, transport).market_breadth(SESSION)
    assert transport.calls == 1


def unrecordable(data_dir: Path) -> Callable[[str, dict[str, Any]], Any]:
    """Refuse, having first made both record files impossible to write."""

    def transport(url: str, body: dict[str, Any]) -> Any:
        (data_dir / FLAG).mkdir(parents=True, exist_ok=True)
        (data_dir / "state").write_text("a file where the folder should be", encoding="utf-8")
        raise http_error(403)

    return transport


def test_a_refusal_recorded_during_the_pacing_wait_stops_the_send(tmp_path: Path) -> None:
    """Another command is refused while we wait our turn: we must not then send."""
    transport = Transport({"get_market_breadth": envelope({"advances": 1})})
    api = NseMcp(
        None,
        data_dir=tmp_path,
        transport=transport,
        clock=lambda: 0.0,  # no time passes, so the second call waits
        sleep=lambda _: nse_mcp.record_block(tmp_path, "refused elsewhere", 403),
    )
    api.market_breadth(SESSION)
    with pytest.raises(NseMcpBlockedError, match="Nothing was sent"):
        api.market_breadth(SESSION)
    assert len(transport.bodies) == 1


# --- redirects, pages and worded denials ---------------------------------------------------------


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, dict[str, Any]]]:
    """A server on this machine answering as `answer` says; `paths` records what was asked."""
    state: dict[str, Any] = {"answer": (200, {}, b"{}"), "paths": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            state["paths"].append(self.path)
            status, headers, content = state["answer"]
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST  # noqa: N815 (the name http.server calls)

        def log_message(self, *args: Any) -> None:
            pass

    monkeypatch.setenv("no_proxy", "127.0.0.1")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", state
    finally:
        httpd.shutdown()
        httpd.server_close()


def through(base: str) -> Callable[[str, dict[str, Any]], Any]:
    """The real HTTP transport, pointed at the local server."""
    return lambda url, body: nse_mcp._post_json(f"{base}/mcp", body)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_not_followed_and_is_a_stop(
    tmp_path: Path, server: tuple[str, dict[str, Any]], code: int
) -> None:
    base, state = server
    state["answer"] = (code, {"Location": f"{base}/elsewhere"}, b"")
    with pytest.raises(NseMcpBlockedError, match=f"HTTP {code}"):
        mcp(tmp_path, through(base)).market_breadth(SESSION)
    assert state["paths"] == ["/mcp"]
    assert nse_mcp.block_reason(tmp_path) is not None


@pytest.mark.parametrize(
    "content",
    [
        b"<!DOCTYPE html><html><body>Please complete the CAPTCHA</body></html>",
        b"  <html><head><title>Resource not found</title></head></html>",
        b"Access Denied",
        b"429 Too Many Requests",
    ],
)
def test_a_page_served_with_status_200_is_a_stop(
    tmp_path: Path, server: tuple[str, dict[str, Any]], content: bytes
) -> None:
    base, state = server
    state["answer"] = (200, {"Content-Type": "text/html"}, content)
    api = mcp(tmp_path, through(base))
    for _ in range(2):
        with pytest.raises(NseMcpBlockedError):
            api.market_breadth(SESSION)
    assert len(state["paths"]) == 1
    assert (tmp_path / STATE).exists()


@pytest.mark.parametrize("content", [b'{"jsonrpc": "2.0", "res', b""])
def test_a_cut_off_or_empty_answer_is_still_retried(
    tmp_path: Path, server: tuple[str, dict[str, Any]], content: bytes
) -> None:
    base, state = server
    state["answer"] = (200, {}, content)
    with pytest.raises(NseMcpError, match="unreachable"):
        mcp(tmp_path, through(base)).market_breadth(SESSION)
    assert len(state["paths"]) == 1 + len(nse_mcp.RETRY_WAITS)
    assert nse_mcp.block_reason(tmp_path) is None


@pytest.mark.parametrize(
    ("code", "content"),
    [
        (503, b"<html><body>Please complete the CAPTCHA to continue</body></html>"),
        (400, b"Access Denied"),
        (500, b'{"error": {"code": 429, "message": "slow down"}}'),
        (404, b"<html><title>Request blocked</title></html>"),
    ],
)
def test_an_error_body_worded_as_a_denial_is_a_stop(
    tmp_path: Path, server: tuple[str, dict[str, Any]], code: int, content: bytes
) -> None:
    base, state = server
    state["answer"] = (code, {}, content)
    api = mcp(tmp_path, through(base))
    for _ in range(2):
        with pytest.raises(NseMcpBlockedError):
            api.market_breadth(SESSION)
    assert len(state["paths"]) == 1
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == code


@pytest.mark.parametrize(
    ("code", "content"),
    [
        (502, b"<html><head><title>502 Bad Gateway</title></head><body>nginx</body></html>"),
        (503, b"<!DOCTYPE html><html><body>Service Temporarily Unavailable</body></html>"),
        (400, b'{"error": "No data for scrip code 451"}'),
        (500, b""),
    ],
)
def test_an_ordinary_error_body_is_still_retried(
    tmp_path: Path, server: tuple[str, dict[str, Any]], code: int, content: bytes
) -> None:
    base, state = server
    state["answer"] = (code, {}, content)
    with pytest.raises(NseMcpError, match="unreachable") as caught:
        mcp(tmp_path, through(base)).market_breadth(SESSION)
    assert not isinstance(caught.value, NseMcpBlockedError)
    assert len(state["paths"]) == 1 + len(nse_mcp.RETRY_WAITS)
    assert nse_mcp.block_reason(tmp_path) is None


def rpc_error(message: str, code: int = -32000) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "error": {"code": code, "message": message}}


@pytest.mark.parametrize(
    "reply",
    [
        rpc_error("Rate limit exceeded"),
        rpc_error("You are being rate-limited"),
        rpc_error("Too Many Requests"),
        rpc_error("upstream returned HTTP 429"),
        rpc_error("slow down", code=429),
        envelope("Access denied", is_error=True),
        envelope("Error: status code 403", is_error=True),
        envelope({"error": "Request blocked"}),
        envelope({"message": "captcha required"}),
        envelope("<html><body>captcha</body></html>"),
        {"message": "Forbidden"},
        envelope({"error": {"code": 429, "message": "Too Many Requests"}}),
        envelope({"error": "Rate limit exceeded", "params": {"symbol": "A"}}),
        envelope({"error": {"code": "429"}}),
        envelope({"error": "slow down", "status": 429, "params": {"symbol": "A"}}),
        envelope({"error": "slow down", "code": "403"}),
        {"error": "slow down", "status": "451"},
    ],
)
def test_a_worded_denial_is_a_stop(tmp_path: Path, reply: dict[str, Any]) -> None:
    transport = Transport({"get_corporate_actions": reply})
    api = mcp(tmp_path, transport)
    for _ in range(2):
        with pytest.raises(NseMcpBlockedError, match="nse-mcp-clear"):
            api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
    assert len(transport.bodies) == 1
    assert (tmp_path / STATE).exists()


@pytest.mark.parametrize(
    "reply",
    [
        rpc_error("Symbol not found"),
        rpc_error("No data for symbol 429"),
        envelope("no data for BLOCKBUSTER in this range", is_error=True),
        envelope({"error": "NSE lookup failed"}),
        envelope({"error": "No data found for AAA"}),
        envelope({"error": "No data for scrip code 451"}),
        envelope("No data for company code 403", is_error=True),
        rpc_error("No data for scrip code 451"),
        envelope({"error": "No data", "params": {"symbol": "A"}, "code": 404}),
    ],
)
def test_an_ordinary_error_is_not_a_refusal(tmp_path: Path, reply: dict[str, Any]) -> None:
    transport = Transport({"get_corporate_actions": reply})
    api = mcp(tmp_path, transport)
    for _ in range(2):
        with pytest.raises(NseMcpError) as caught:
            api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
        assert not isinstance(caught.value, NseMcpBlockedError)
    assert len(transport.bodies) == 2
    assert nse_mcp.block_reason(tmp_path) is None


def test_an_answer_with_rows_is_never_a_denial(tmp_path: Path) -> None:
    answer = {"actions": [{"purpose": "Forbidden"}], "message": "rate limit: 1 per second"}
    api = mcp(tmp_path, Transport({"get_corporate_actions": envelope(answer)}))
    assert api.corporate_actions("AAA", date(2029, 1, 1), SESSION) == answer["actions"]


# --- the nightly check -------------------------------------------------------------------------


@pytest.mark.leakage
def test_a_refusal_part_way_through_a_check_is_never_a_pass(tmp_path: Path) -> None:
    """One refused history call among many confirmed symbols must not leave `ok`."""
    names = [f"S{n:02}" for n in range(20)]
    quotes = [
        {"symbol": s, "close": 102.4, "volume": 1500, "date": SESSION.isoformat()}
        for s in names[1:]
    ]
    transport = Transport(
        {"get_bulk_quote": envelope({"quotes": quotes}), "get_stock_history": http_error(403)}
    )
    frame = pl.DataFrame({"symbol": names, "close": [102.4] * 20, "volume": [1500] * 20})
    report = check_closes(client(transport), frame, SESSION)
    assert report.status == "blocked"
    assert "nse-mcp-clear" in report.blocked
    assert len(transport.bodies) == 2


@pytest.mark.leakage
def test_a_mismatch_confirmed_before_the_refusal_stays_suspect(tmp_path: Path) -> None:
    sent: list[str] = []

    def transport(url: str, body: dict[str, Any]) -> Any:
        sent.append(body["params"]["name"])
        if sent.count("get_stock_history") > 1:
            raise http_error(403)
        if body["params"]["name"] == "get_bulk_quote":
            return envelope({"quotes": []})
        return recorded("stock_history")

    frame = pl.DataFrame(
        {"symbol": ["AAA", "BBB"], "close": [110.0, 110.0], "volume": [1500, 1500]}
    )
    report = check_closes(client(transport), frame, SESSION, required=["AAA", "BBB"])
    assert report.status == "suspect"
    assert list(report.mismatches) == ["AAA"]
    assert report.blocked


def steps_for(data: Path, transport: Any) -> list[Any]:
    return default_steps(
        data,
        nse=lambda: mcp(data, transport),
        etfs=[],
        previous_session=lambda day: SESSION,
        now=lambda: datetime(2030, 1, 6, 19, 30, tzinfo=IST),
    )


def nse_step(data: Path, transport: Any) -> Any:
    return next(s for s in steps_for(data, transport) if s.name == "nse_check")


def report_of(data: Path) -> dict[str, Any]:
    path = data / "checks" / "nse_mcp" / f"{SESSION.isoformat()}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_blocked_check_returns_a_note_and_sends_nothing_next_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seed(tmp_path, "102.40")
    transport = Refusing(http_error(403))
    for _ in range(2):
        step = nse_step(tmp_path, transport)
        note = step.run(TODAY)
        assert note.startswith("blocked, `qp data nse-mcp-clear`")
        assert step.note_means == "degraded"
        assert report_of(tmp_path)["status"] == "blocked"
        next_process()
    assert transport.calls == 1
    assert "blocked" in caplog.text


def test_the_note_reaches_the_daily_result_and_alert(tmp_path: Path) -> None:
    class Calendar:
        def last_completed_session(self, now: datetime) -> date:
            return TODAY

        def sessions_between(self, done: date, latest: date) -> list[date]:
            return [TODAY]

        def next_session(self, day: date) -> date:
            return date(2030, 1, 7)

    seed(tmp_path, "102.40")
    steps = [
        s if s.name == "nse_check" else type(s)(s.name, lambda _: None, needs=s.needs)
        for s in steps_for(tmp_path, Refusing(http_error(403)))
        if s.name in {"health_check", "market_data", "nse_check"}
    ]
    alerts: list[str] = []
    outcome = run_daily(
        RunContext(
            data_dir=tmp_path,
            now=datetime(2030, 1, 6, 19, 30, tzinfo=IST),
            calendar=Calendar(),  # type: ignore[arg-type]
            steps=steps,
            max_pending=5,
            notify=alerts.append,
        )
    )
    assert outcome.status == "success"
    assert "nse_check degraded: blocked, `qp data nse-mcp-clear`" in outcome.detail
    assert any("nse-mcp-clear" in alert for alert in alerts)


@pytest.mark.parametrize("earlier", ["blocked", "skipped"])
def test_a_blocked_check_never_fails_the_run(tmp_path: Path, earlier: str) -> None:
    folder = tmp_path / "checks" / "nse_mcp"
    folder.mkdir(parents=True)
    for day in ("2030-01-01", "2030-01-02"):
        (folder / f"{day}.json").write_text(json.dumps({"status": earlier}), encoding="utf-8")
    seed(tmp_path, "102.40")
    refuse(tmp_path)
    note = nse_step(tmp_path, Refusing(OSError())).run(TODAY)
    assert note.startswith("blocked, `qp data nse-mcp-clear`")
    assert report_of(tmp_path)["status"] == "blocked"


def test_a_block_is_noted_even_with_no_stored_closes(tmp_path: Path) -> None:
    refuse(tmp_path)
    transport = Refusing(OSError("must not be called"))
    note = nse_step(tmp_path, transport).run(TODAY)
    assert note.startswith("blocked, `qp data nse-mcp-clear`")
    assert report_of(tmp_path)["status"] == "blocked"
    assert transport.calls == 0


def test_a_blocked_report_is_not_a_lag_problem_on_a_normal_night(tmp_path: Path) -> None:
    seed(tmp_path, "102.40")
    steps = default_steps(
        tmp_path,
        nse=lambda: mcp(tmp_path, Refusing(http_error(403))),
        etfs=[],
        previous_session=lambda day: SESSION,
        latest=lambda: TODAY,
        now=lambda: datetime(2030, 1, 6, 19, 30, tzinfo=IST),  # TODAY, the same evening
    )
    run = next(s for s in steps if s.name == "nse_check").run
    assert run is not None
    run(TODAY)
    report = report_of(tmp_path)
    assert (report["status"], report["lag_problem"]) == ("blocked", False)


def test_after_one_refusal_later_nights_keep_completing(tmp_path: Path) -> None:
    nights = [date(2030, 1, d) for d in (4, 7, 8, 9, 10)]
    priced: list[date] = []
    flagged: list[date] = []
    alerts: list[str] = []
    transport = Refusing(http_error(403))
    seed(tmp_path, "102.40")

    class Calendar:
        def __init__(self, latest: date) -> None:
            self.latest = latest

        def last_completed_session(self, now: datetime) -> date:
            return self.latest

        def sessions_between(self, done: date, latest: date) -> list[date]:
            return [d for d in nights if done < d <= latest]

        def next_session(self, day: date) -> date:
            return day + timedelta(days=1)

    for night in nights:
        next_process()
        steps = default_steps(
            tmp_path,
            nse=lambda: mcp(tmp_path, transport),
            etfs=[],
            previous_session=lambda day: SESSION if day == nights[0] else day - timedelta(days=1),
            risk_flags=flagged.append,  # type: ignore[arg-type]
        )
        fakes = {"health_check": lambda _: None, "market_data": priced.append}
        outcome = run_daily(
            RunContext(
                data_dir=tmp_path,
                now=datetime(night.year, night.month, night.day, 19, 30, tzinfo=IST),
                calendar=Calendar(night),  # type: ignore[arg-type]
                steps=[replace(s, run=fakes[s.name]) if s.name in fakes else s for s in steps],
                max_pending=5,
                notify=alerts.append,
            )
        )
        assert outcome.status == "success", outcome.detail
        assert "nse_check degraded: blocked, `qp data nse-mcp-clear`" in outcome.detail
        assert "nse-mcp-clear" in alerts[-1]
    assert priced == nights and flagged == nights
    assert len(alerts) == len(nights)
    assert transport.calls == 1


def test_a_refusal_that_cannot_be_recorded_fails_the_nightly_step(tmp_path: Path) -> None:
    seed(tmp_path, "102.40")
    with pytest.raises(nse_web.NseRecordError, match="NOT recorded"):
        nse_step(tmp_path, unrecordable(tmp_path)).run(TODAY)


# --- the CLI -----------------------------------------------------------------------------------


def test_the_clear_command_removes_only_the_mcp_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse(tmp_path)
    nse_web.record_block(tmp_path, "website refused", datetime.now(UTC).isoformat())
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["data", "nse-mcp-clear"])
    assert result.exit_code == 0 and "was blocked" in result.output and "cleared" in result.output
    assert nse_mcp.block_reason(tmp_path) is None
    assert nse_web.block_reason(tmp_path) is not None
    again = runner.invoke(app, ["data", "nse-mcp-clear"])
    assert again.exit_code == 0 and "not blocked" in again.output


def test_data_verify_is_refused_while_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse(tmp_path)
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the comparison started while NSE MCP is blocked")

    monkeypatch.setattr(verify, "verify_files", boom)
    result = CliRunner().invoke(app, ["data", "verify"])
    assert result.exit_code == 1
    assert "Blocked" in result.output and "nse-mcp-clear" in result.output


def test_data_verify_writes_no_flags_when_refused_part_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(tmp_path, "102.40")
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))

    def refused(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        with pytest.raises(NseMcpBlockedError):
            mcp(tmp_path, Refusing(http_error(403))).market_breadth(SESSION)
        return []

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("flags written from an unfinished MCP comparison")

    monkeypatch.setattr(verify, "sample_symbol_months", lambda *a, **k: [])
    monkeypatch.setattr(verify, "verify_mcp", refused)
    monkeypatch.setattr(verify, "write_flags", boom)
    result = CliRunner().invoke(app, ["data", "verify", "--report", str(tmp_path / "r.md")])
    assert result.exit_code == 1
    assert "Blocked" in result.output and "nse-mcp-clear" in result.output


def verify_with(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: Callable[[str, dict[str, Any]], Any],
) -> Any:
    seed(tmp_path, "102.40")
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    sample = [("AAA", 2030, 1, SESSION), ("BBB", 2030, 1, SESSION)]
    monkeypatch.setattr(verify, "sample_symbol_months", lambda *a, **k: sample)

    def client_for(cache: Path, *, data_dir: Path) -> NseMcp:
        return NseMcp(None, data_dir=data_dir, transport=transport, sleep=lambda _: None)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("flags written from a refused comparison")

    monkeypatch.setattr("qp.cli.NseMcp", client_for)
    monkeypatch.setattr(verify, "write_flags", boom)
    return CliRunner().invoke(app, ["data", "verify", "--report", str(tmp_path / "r.md")])


def test_data_verify_writes_no_flags_on_a_worded_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = Transport({"get_stock_history": envelope("rate limit hit", is_error=True)})
    result = verify_with(tmp_path, monkeypatch, transport)
    assert result.exit_code == 1 and "nse-mcp-clear" in result.output
    assert len(transport.bodies) == 1
    assert not (tmp_path / "r.md").exists()


def test_data_verify_says_so_when_the_refusal_cannot_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = verify_with(tmp_path, monkeypatch, unrecordable(tmp_path))
    assert result.exit_code == 1
    assert "Blocked" in result.output and "NOT recorded" in result.output
    assert not (tmp_path / "r.md").exists()


# --- review lows: more shapes and wordings of a refusal ------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        {"error": 429},
        envelope({"error": 429}),
        envelope({"error": "slow", "statusCode": 429}),
        envelope({"error": {"message": "slow", "data": {"status": 429}}}),
        {"jsonrpc": "2.0", "id": 1, "error": {"message": "slow", "data": {"statusCode": 429}}},
        envelope({"status": 429}, is_error=True),
        envelope({"code": "429", "symbol": "A"}, is_error=True),
        {"status": 429},
        {"code": 403, "data": {"symbol": "A"}},
        envelope({"error": {"type": "rate_limit_exceeded"}}),
        envelope({"errors": [{"code": 429}]}),
        envelope({"errors": ["Too Many Requests"]}),
        {"errors": [429]},
        rpc_error("HTTP Error 429: slow down"),
        rpc_error("HTTP/1.1 429"),
        rpc_error("HTTP/2 403"),
        envelope("error code: 429", is_error=True),
        envelope({"error": "You have been blocked"}),
        envelope("Your IP address has been blocked", is_error=True),
    ],
)
def test_more_shapes_of_a_refusal_are_a_stop(tmp_path: Path, reply: dict[str, Any]) -> None:
    transport = Transport({"get_corporate_actions": reply})
    api = mcp(tmp_path, transport)
    for _ in range(2):
        with pytest.raises(NseMcpBlockedError, match="nse-mcp-clear"):
            api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
    assert len(transport.bodies) == 1


@pytest.mark.parametrize(
    "reply",
    [
        envelope({"error": "No data", "rows": [403, 429]}),
        envelope({"error": "Symbol not found", "data": {"volume": 429, "trades": 403}}),
        envelope({"errors": ["Symbol not found", "No data for scrip code 451"]}),
        envelope({"errors": [{"symbol": "A", "code": 404}]}),
        envelope("code 451", is_error=True),
        envelope({"code": 404, "symbol": "A"}, is_error=True),
        rpc_error("No data for HTTPLTD 429"),
        envelope({"error": "Scrip has been blocked for trading"}),
        envelope({"error": {"type": "not_found", "message": "Symbol not found"}}),
    ],
)
def test_more_ordinary_errors_stay_ordinary(tmp_path: Path, reply: dict[str, Any]) -> None:
    api = mcp(tmp_path, Transport({"get_corporate_actions": reply}))
    try:  # an `errors` list beside rows is still an answer; the others are errors
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
    except NseMcpError as caught:
        assert not isinstance(caught, NseMcpBlockedError)
    assert nse_mcp.block_reason(tmp_path) is None


def test_rows_with_status_like_numbers_are_an_answer(tmp_path: Path) -> None:
    answer = {"actions": [{"code": 429, "status": 403}], "status": "ok"}
    api = mcp(tmp_path, Transport({"get_corporate_actions": envelope(answer)}))
    assert api.corporate_actions("AAA", date(2029, 1, 1), SESSION) == answer["actions"]


# --- review lows: a very deeply nested error body ------------------------------------------------

DEEP = 30_000
NESTED = b'{"error": ' + b"[" * DEEP + b"]" * DEEP + b"}"


@pytest.mark.parametrize("code", [200, 500])
def test_a_deeply_nested_body_is_an_mcp_error(
    tmp_path: Path, server: tuple[str, dict[str, Any]], code: int
) -> None:
    base, state = server
    state["answer"] = (code, {}, NESTED)
    with pytest.raises(NseMcpError):
        mcp(tmp_path, through(base)).market_breadth(SESSION)


def nested(levels: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(levels):
        value = [value]
    return value


@pytest.mark.parametrize(
    "reply",
    [
        {"error": nested(DEEP)},
        {"error": {"message": nested(DEEP)}},
        envelope("[" * DEEP + "]" * DEEP),
        envelope("[" * DEEP + "]" * DEEP, is_error=True),
    ],
)
def test_a_deeply_nested_reply_is_an_mcp_error(tmp_path: Path, reply: dict[str, Any]) -> None:
    api = mcp(tmp_path, Transport({"get_corporate_actions": reply}))
    with pytest.raises(NseMcpError):
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)


def test_a_refusing_code_beside_a_deeply_nested_error_is_still_a_stop(tmp_path: Path) -> None:
    reply = {"error": {"code": 429, "message": nested(DEEP)}}
    api = mcp(tmp_path, Transport({"get_corporate_actions": reply}))
    with pytest.raises(NseMcpBlockedError):
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)


# --- review lows: the request count --------------------------------------------------------------


def test_requests_counts_every_send_retries_included(tmp_path: Path) -> None:
    transport = Refusing(TimeoutError())
    api = mcp(tmp_path, transport)
    for _ in range(2):
        with pytest.raises(NseMcpError):
            api.market_breadth(SESSION)
    assert api.requests == transport.calls == 2 * (1 + len(nse_mcp.RETRY_WAITS))


@pytest.mark.parametrize(
    "beside", [{"error": "", "code": 451}, {"error": False, "status": 403}], ids=["blank", "false"]
)
def test_an_empty_error_does_not_make_a_status_beside_it_a_refusal(
    tmp_path: Path, beside: dict[str, Any]
) -> None:
    answer = {**beside, "actions": [{"purpose": "Dividend"}], "data": [{"symbol": "AAA"}]}
    api = mcp(tmp_path, Transport({"get_corporate_actions": envelope(answer)}))
    assert api.corporate_actions("AAA", date(2029, 1, 1), SESSION) == answer["actions"]
    assert nse_mcp.block_reason(tmp_path) is None


def test_a_top_level_code_beside_rows_is_an_answer(tmp_path: Path) -> None:
    answer = {"code": 451, "actions": [{"purpose": "Dividend"}]}
    api = mcp(tmp_path, Transport({"get_corporate_actions": envelope(answer)}))
    assert api.corporate_actions("AAA", date(2029, 1, 1), SESSION) == answer["actions"]
    assert nse_mcp.block_reason(tmp_path) is None


def test_errors_beside_a_result_are_a_stop(tmp_path: Path) -> None:
    reply = {**envelope({"actions": []}), "errors": [429]}
    api = mcp(tmp_path, Transport({"get_corporate_actions": reply}))
    with pytest.raises(NseMcpBlockedError):
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)


@pytest.mark.parametrize("empty", ["", False, 0, {}, []])
def test_an_empty_error_does_not_hide_a_refusing_code(tmp_path: Path, empty: object) -> None:
    api = mcp(tmp_path, Transport({"get_corporate_actions": {"error": empty, "code": 429}}))
    with pytest.raises(NseMcpBlockedError):
        api.corporate_actions("AAA", date(2029, 1, 1), SESSION)
