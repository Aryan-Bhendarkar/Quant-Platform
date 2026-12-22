"""A refusal from NSE survives across scheduled runs (P0-19, ADR 0017 clause 6 and ADR 0021).

Every run here is a "new process" in the only way that matters: nothing is carried in memory, only
what is under the data folder. The clock is injected; nothing sleeps; nothing reaches a network.
A refusal never expires: only `clear_block` (`qp data nse-clear`) ends it.
"""

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pipelines.news import news_job
from qp.cli import app
from qp.data import nse_circulars
from qp.data import nse_web as web
from qp.data import official_bhavcopy as official
from qp.data.nse_web import NseBlockedError
from qp.llm import claude

T0 = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
STATE = "state/nse_refusal.json"


def _refuse(data_dir: Path, *, status: int = 403, when: datetime = T0) -> None:
    error = NseBlockedError("refused", host="www.example-nse.test", status=status)
    web.record_block(data_dir, str(error), when.isoformat(), error=error, run_id="run-1")


class _Refusing:
    """A transport that counts what reaches it and always answers 403."""

    def __init__(self) -> None:
        self.calls = 0

    def get_json(self, url: str) -> object:
        self.calls += 1
        raise NseBlockedError("403", host="www.example-nse.test", status=403)

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.calls += 1
        raise NseBlockedError("403", host="www.example-nse.test", status=403)


def test_a_refusal_is_written_atomically_with_host_status_time_and_run(tmp_path: Path) -> None:
    _refuse(tmp_path, status=429)
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["host"] == "www.example-nse.test"
    assert record["status"] == 429
    assert record["run_id"] == "run-1"
    assert datetime.fromisoformat(record["refused_at"]) == T0
    assert not list((tmp_path / "state").glob("*.tmp*"))  # no half-written file left behind


@pytest.mark.parametrize("status", sorted(web.BLOCKED_STATUSES))
def test_every_refusal_status_blocks(tmp_path: Path, status: int) -> None:
    _refuse(tmp_path, status=status)
    assert web.block_reason(tmp_path, now=T0 + timedelta(minutes=1)) is not None


def test_the_refusal_survives_two_runs_and_two_transports(tmp_path: Path) -> None:
    first = _Refusing()
    assert web.block_reason(tmp_path, now=T0) is None
    with pytest.raises(NseBlockedError):
        first.get_json("x")
    web.record_block(
        tmp_path, "403", T0.isoformat(), error=NseBlockedError("403", status=403), run_id="a"
    )
    built: list[object] = []  # the next scheduled run: its transport factory must never be used

    def second_run_transport() -> _Refusing:
        built.append(1)
        return _Refusing()

    reason = web.block_reason(tmp_path, now=T0 + timedelta(hours=1))
    assert reason is not None
    with pytest.raises(NseBlockedError, match="refused"):
        web.require_not_blocked(tmp_path, now=T0 + timedelta(hours=1))
    outcome = official._download(
        tmp_path, date(2026, 12, 19), second_run_transport, lambda: T0 + timedelta(hours=1)
    )
    assert outcome == "blocked"
    assert built == []  # no transport was even built for the second run


def test_a_refusal_stays_in_force_after_any_elapsed_time(tmp_path: Path) -> None:
    # Replaces the 24 h cool-down tests: the owner decided a refusal never expires (ADR 0021).
    assert not hasattr(web, "REFUSAL_COOL_DOWN")
    _refuse(tmp_path)
    for elapsed in (timedelta(hours=1), timedelta(hours=24), timedelta(days=400)):
        assert web.block_reason(tmp_path, now=T0 + elapsed) is not None
        with pytest.raises(NseBlockedError):
            web.require_not_blocked(tmp_path, now=T0 + elapsed)
    assert (tmp_path / STATE).exists()


def test_only_clear_block_ends_a_refusal(tmp_path: Path) -> None:
    _refuse(tmp_path)
    assert web.block_reason(tmp_path, now=T0 + timedelta(days=400)) is not None
    assert web.clear_block(tmp_path) is True
    assert web.block_reason(tmp_path, now=T0 + timedelta(days=400)) is None


def test_a_later_refusal_does_not_wrongly_restart_or_release_anything(tmp_path: Path) -> None:
    _refuse(tmp_path)
    _refuse(tmp_path, when=T0 + timedelta(days=30), status=429)
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 429  # the latest refusal is what is shown
    for elapsed in (timedelta(days=30, seconds=1), timedelta(days=400)):
        assert web.block_reason(tmp_path, now=T0 + elapsed) is not None
    assert web.clear_block(tmp_path) is True
    assert web.block_reason(tmp_path) is None


@pytest.mark.parametrize(
    "content",
    ["", "{not json", "[]", '{"host": "h"}', '{"refused_at": "yesterday"}', '{"refused_at": 5}'],
)
def test_a_corrupt_state_file_fails_safe_as_blocked(tmp_path: Path, content: str) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / STATE).write_text(content, encoding="utf-8")
    reason = web.block_reason(tmp_path, now=T0 + timedelta(days=365))
    assert reason is not None and "unreadable" in reason
    with pytest.raises(NseBlockedError):
        web.require_not_blocked(tmp_path, now=T0 + timedelta(days=365))


def test_a_binary_state_file_fails_safe_as_blocked(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / STATE).write_bytes(b"\xff\xfe\x00\x80")
    assert web.block_reason(tmp_path, now=T0) is not None


def test_a_legacy_flag_file_alone_still_blocks_and_never_expires(tmp_path: Path) -> None:
    (tmp_path / web.BLOCK_FLAG).write_text("refused\n", encoding="utf-8")
    assert web.block_reason(tmp_path, now=T0 + timedelta(days=400)) is not None


def test_clear_removes_the_block_and_the_next_request_is_allowed(tmp_path: Path) -> None:
    _refuse(tmp_path)
    assert web.clear_block(tmp_path) is True
    assert web.block_reason(tmp_path, now=T0) is None
    assert not (tmp_path / STATE).exists() and not (tmp_path / web.BLOCK_FLAG).exists()
    assert web.clear_block(tmp_path) is False  # nothing left to clear


def test_clear_also_clears_a_corrupt_state_file(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / STATE).write_text("{", encoding="utf-8")
    assert web.clear_block(tmp_path) is True
    assert web.block_reason(tmp_path, now=T0) is None


def test_the_daily_bhavcopy_step_stops_on_a_refusal_written_by_another_step(
    tmp_path: Path,
) -> None:
    _refuse(tmp_path)
    transport = _Refusing()
    outcome = official._download(
        tmp_path,
        date(2026, 12, 19),
        lambda: transport,
        lambda: T0 + timedelta(hours=2),
    )
    assert outcome == "blocked"
    assert transport.calls == 0


def test_a_refusal_in_the_bhavcopy_step_is_remembered_with_its_host_and_status(
    tmp_path: Path,
) -> None:
    transport = _Refusing()
    outcome = official._download(tmp_path, date(2026, 12, 19), lambda: transport, lambda: T0)
    assert outcome == "blocked" and transport.calls == 1
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 403 and record["host"] == "www.example-nse.test"


# --- the owner commands ------------------------------------------------------------------------


def test_data_fetch_is_refused_while_blocked_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    _refuse(data_dir, when=datetime.now(UTC))
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    listing = tmp_path / "list.txt"
    listing.write_text("https://www.example-nse.test/a.pdf\n", encoding="utf-8")

    def boom() -> object:
        raise AssertionError("a request was prepared while NSE is blocked")

    monkeypatch.setattr(web, "nse_transport", boom)
    result = CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert result.exit_code == 1
    assert "Blocked" in result.output and "nse-clear" in result.output


def test_data_circulars_search_is_refused_while_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(tmp_path, when=datetime.now(UTC))
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))

    def boom() -> object:
        raise AssertionError("a request was prepared while NSE is blocked")

    monkeypatch.setattr(web, "nse_transport", boom)
    result = CliRunner().invoke(app, ["data", "circulars", "search"])
    assert result.exit_code == 1 and "nse-clear" in result.output


def test_nse_clear_command_removes_the_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(tmp_path, when=datetime.now(UTC))
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["data", "nse-clear"])
    assert result.exit_code == 0 and "cleared" in result.output
    assert web.block_reason(tmp_path) is None
    again = runner.invoke(app, ["data", "nse-clear"])
    assert again.exit_code == 0 and "not blocked" in again.output


# --- one refusal stops every other caller -------------------------------------------------------

FILE_URL = "https://nsearchives.nseindia.in/content/x.pdf"


class _RefusingNews:
    """Counts requests; used where a transport must never be asked."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def get_json(self, url: str) -> object:
        self.urls.append(url)
        raise NseBlockedError("403", host="www.example-nse.test", status=403)


def _no_feed(url: str) -> bytes:
    return b'<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>'


def _run_news(data_dir: Path, transport: object) -> str:
    def no_model(*args: object, **kwargs: object) -> object:
        raise claude.ClaudeError("no model in this test")

    return news_job(
        data_dir,
        latest=lambda: date(2026, 12, 18),
        symbols=lambda _: ["AAA"],
        transport=lambda: transport,
        now=lambda: T0,
        runner=no_model,  # type: ignore[arg-type]
        feed_get=_no_feed,
    )()


def test_a_refusal_recorded_by_data_fetch_blocks_the_news_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.reset_run_budget()
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    listing = tmp_path / "list.txt"
    listing.write_text(FILE_URL + "\n", encoding="utf-8")
    fetching = _Refusing()
    monkeypatch.setattr(web, "nse_transport", lambda: fetching)
    result = CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert result.exit_code == 1 and fetching.calls == 1
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 403 and record["host"] == "www.example-nse.test"

    news_transport = _RefusingNews()
    troubles = _run_news(tmp_path, news_transport)
    assert news_transport.urls == []  # the news step sent nothing
    assert "collect failed" in troubles and "refused" in troubles


def test_a_refusal_recorded_by_the_news_step_blocks_data_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_news(tmp_path, _RefusingNews())
    assert web.block_reason(tmp_path) is not None
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    listing = tmp_path / "list.txt"
    listing.write_text(FILE_URL + "\n", encoding="utf-8")

    def boom() -> object:
        raise AssertionError("a request was prepared while NSE is blocked")

    monkeypatch.setattr(web, "nse_transport", boom)
    result = CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert result.exit_code == 1 and "nse-clear" in result.output


def test_data_fetch_writes_the_refusal_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.reset_run_budget()
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    listing = tmp_path / "list.txt"
    listing.write_text(FILE_URL + "\n", encoding="utf-8")
    monkeypatch.setattr(web, "nse_transport", _Refusing)
    CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert (tmp_path / STATE).exists() and (tmp_path / web.BLOCK_FLAG).exists()


def test_circulars_search_writes_the_refusal_even_when_the_error_is_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.reset_run_budget()
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "nse_transport", _Refusing)

    def wrapped(*args: object, **kwargs: object) -> object:
        try:
            raise NseBlockedError("403", host="www.example-nse.test", status=403)
        except NseBlockedError as cause:
            raise nse_circulars.CircularsError("circular search failed") from cause

    monkeypatch.setattr(nse_circulars, "search", wrapped)
    result = CliRunner().invoke(app, ["data", "circulars", "search", "--no-audit"])
    assert result.exit_code == 1
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 403


# --- the shared transport enforces the block itself ---------------------------------------------


def test_the_shared_transport_sends_nothing_while_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.reset_run_budget()
    _refuse(tmp_path)
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    inner = _Refusing()
    transport = web.ThrottledTransport(inner)
    with pytest.raises(NseBlockedError, match="Blocked"):
        transport.get_json(FILE_URL)
    with pytest.raises(NseBlockedError, match="Blocked"):
        transport.download(FILE_URL, tmp_path / "x.pdf")
    assert inner.calls == 0
    assert web.requests_made() == 0  # not even counted against the run's budget


# --- the record is written robustly -------------------------------------------------------------


def test_a_transient_permission_error_on_replace_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.replace
    attempts: list[int] = []

    def flaky(src: object, dst: object) -> None:
        attempts.append(1)
        if len(attempts) <= 2:
            raise PermissionError("held by a scanner")
        real(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(web.os, "replace", flaky)
    monkeypatch.setattr(web, "_sleep", lambda _: None)
    _refuse(tmp_path)
    assert web.block_reason(tmp_path) is not None
    assert not list((tmp_path / "state").glob("*.tmp"))


def test_a_failure_to_write_the_record_does_not_hide_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(src: object, dst: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(web.os, "replace", denied)
    monkeypatch.setattr(web, "_sleep", lambda _: None)
    transport = _Refusing()
    outcome = official._download(tmp_path, date(2026, 12, 19), lambda: transport, lambda: T0)
    assert outcome == "blocked" and transport.calls == 1
    assert not list((tmp_path / "state").glob("*.tmp"))  # temp files are cleaned up


# --- a refusal is never sent again, even when recording it fails ---------------------------------


def _write_denied(*args: object, **kwargs: object) -> None:
    raise PermissionError("denied")


def _break_state_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web.os, "replace", _write_denied)
    monkeypatch.setattr(web, "_sleep", lambda _: None)


def _break_all_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    _break_state_file(monkeypatch)
    monkeypatch.setattr(Path, "write_text", _write_denied)


@pytest.fixture
def paced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[float]:
    """A private throttle folder and a fake clock: nothing really sleeps."""
    folder = tmp_path / "throttle"
    folder.mkdir()
    clock = [1000.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(web, "_state_dir", lambda: folder)
    monkeypatch.setattr(web, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(web, "_wall", lambda: clock[0])
    monkeypatch.setattr(web, "_sleep", sleep)
    web.reset_run_budget()
    return clock


@pytest.mark.parametrize("method", ["get_json", "download"])
def test_the_transport_records_the_refusal_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[float], method: str
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    transport = web.ThrottledTransport(_Refusing())
    args = (FILE_URL,) if method == "get_json" else (FILE_URL, tmp_path / "x.pdf")
    with pytest.raises(NseBlockedError):
        getattr(transport, method)(*args)
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 403 and record["host"] == "www.example-nse.test"


def test_every_transport_stops_after_a_refusal_even_with_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[float]
) -> None:
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    with pytest.raises(NseBlockedError):
        web.ThrottledTransport(_Refusing()).get_json(FILE_URL)
    other = _Refusing()
    with pytest.raises(NseBlockedError, match="Blocked"):
        web.ThrottledTransport(other).get_json(FILE_URL)
    assert other.calls == 0
    assert web.block_reason(tmp_path) is not None  # daily steps and commands see it too


def test_the_latch_is_set_before_the_write_is_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_all_writes(monkeypatch)
    with pytest.raises(web.NseRecordError):
        _refuse(tmp_path)
    assert web.block_reason(tmp_path) is not None


def test_a_failed_state_write_falls_back_to_the_flag_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_state_file(monkeypatch)
    _refuse(tmp_path)
    assert not (tmp_path / STATE).exists()
    assert (tmp_path / web.BLOCK_FLAG).exists()
    web.forget_refusal_in_memory()  # the next run is a new process
    assert web.block_reason(tmp_path) is not None


def test_the_daily_step_fails_loudly_when_nothing_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_all_writes(monkeypatch)
    transport = _Refusing()
    with pytest.raises(web.NseRecordError, match="NOT recorded"):
        official._download(tmp_path, date(2026, 12, 19), lambda: transport, lambda: T0)
    assert official._download(tmp_path, date(2026, 12, 19), lambda: transport, lambda: T0) == (
        "blocked"
    )
    assert transport.calls == 1


def test_data_fetch_keeps_the_refusal_when_nothing_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[float]
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    listing = tmp_path / "list.txt"
    listing.write_text(FILE_URL + "\n", encoding="utf-8")
    monkeypatch.setattr(web, "nse_transport", _Refusing)
    _break_all_writes(monkeypatch)
    result = CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert "STOPPED: 403" in result.output and "NOT recorded" in result.output


def test_the_news_step_reports_the_refusal_when_nothing_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = web.record_block

    def unwritable(*args: object, **kwargs: object) -> None:
        with monkeypatch.context() as broken:
            _break_all_writes(broken)
            real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(web, "record_block", unwritable)
    troubles = _run_news(tmp_path, _RefusingNews())
    assert "collect failed (NseBlockedError" in troubles and "NOT recorded" in troubles


def test_a_locked_part_file_does_not_replace_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "unlink", _write_denied)
    with pytest.raises(NseBlockedError):
        web.fetch(_Refusing(), FILE_URL, tmp_path)


@pytest.mark.parametrize("method", ["get_json", "download"])
def test_a_block_that_appears_during_the_pacing_wait_stops_the_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[float], method: str
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))

    class Fine:
        calls = 0

        def get_json(self, url: str) -> object:
            self.calls += 1
            return {}

        def download(self, url: str, destination: Path) -> tuple[str, int]:
            self.calls += 1
            destination.write_bytes(b"%PDF" + b"x" * 4000)
            return "digest", 4004

    inner = Fine()
    transport = web.ThrottledTransport(inner)
    transport.get_json(FILE_URL)

    def refused_elsewhere(seconds: float) -> None:  # another command is refused while we wait
        (tmp_path / web.BLOCK_FLAG).write_text("refused\n", encoding="utf-8")
        paced[0] += seconds

    monkeypatch.setattr(web, "_sleep", refused_elsewhere)
    args = (FILE_URL,) if method == "get_json" else (FILE_URL, tmp_path / "x.pdf")
    with pytest.raises(NseBlockedError, match="Blocked"):
        getattr(transport, method)(*args)
    assert inner.calls == 1
    assert web.requests_made() == 1


def test_a_deeply_nested_state_file_blocks_and_can_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / STATE).write_text("[" * 200_000, encoding="utf-8")
    reason = web.block_reason(tmp_path)
    assert reason is not None and "unreadable" in reason
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["data", "nse-clear"])
    assert result.exit_code == 0 and "cleared" in result.output
    assert web.block_reason(tmp_path) is None


@pytest.mark.parametrize("name", [STATE, web.BLOCK_FLAG])
def test_nse_clear_works_when_a_record_is_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    (tmp_path / name).mkdir(parents=True)
    assert web.block_reason(tmp_path) is not None
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["data", "nse-clear"])
    assert result.exit_code == 0 and "cleared" in result.output
    assert web.block_reason(tmp_path) is None


# --- "nothing was sent" is not a new refusal ----------------------------------------------------


def test_a_not_sent_error_does_not_overwrite_the_recorded_refusal(tmp_path: Path) -> None:
    _refuse(tmp_path, status=429)
    before = (tmp_path / STATE).read_bytes()
    with pytest.raises(NseBlockedError) as caught:
        web.require_not_blocked(tmp_path)
    assert web.remember_refusal(tmp_path, caught.value) is None
    assert (tmp_path / STATE).read_bytes() == before


def test_data_fetch_keeps_the_record_when_a_block_appears_before_the_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[float]
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    listing = tmp_path / "list.txt"
    listing.write_text(FILE_URL + "\n", encoding="utf-8")
    inner = _Refusing()

    def refused_elsewhere() -> web.ThrottledTransport:  # after the command's own first check
        _refuse(tmp_path, status=429)
        web.forget_refusal_in_memory()
        return web.ThrottledTransport(inner)

    monkeypatch.setattr(web, "nse_transport", refused_elsewhere)
    result = CliRunner().invoke(app, ["data", "fetch", str(listing)])
    assert result.exit_code == 1 and inner.calls == 0
    record = json.loads((tmp_path / STATE).read_text(encoding="utf-8"))
    assert record["status"] == 429 and record["run_id"] == "run-1"


def test_a_not_sent_error_is_recorded_when_nothing_is_on_disk(tmp_path: Path) -> None:
    with pytest.raises(web.NseRecordError), pytest.MonkeyPatch.context() as broken:
        _break_all_writes(broken)
        _refuse(tmp_path)  # only this process knows about the refusal
    with pytest.raises(NseBlockedError) as caught:
        web.require_not_blocked(tmp_path)
    assert web.remember_refusal(tmp_path, caught.value) is None
    assert (tmp_path / STATE).exists()  # now the next run knows too


# --- the tests themselves never touch a real data folder -----------------------------------------


def test_a_refusal_cannot_be_written_or_cleared_outside_the_test_folders() -> None:
    outside = Path(__file__).parent / "not-a-test-folder"
    with pytest.raises(AssertionError, match="outside the test folders"):
        web.record_block(outside, "403", T0.isoformat())
    with pytest.raises(AssertionError, match="outside the test folders"):
        web.clear_block(outside)
    assert not outside.exists()
