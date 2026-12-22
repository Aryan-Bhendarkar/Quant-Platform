"""A refusal from NSE survives across scheduled runs (P0-19, ADR 0017 clause 6 and ADR 0021).

Every run here is a "new process" in the only way that matters: nothing is carried in memory, only
what is under the data folder. The clock is injected; nothing sleeps.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qp.cli import app
from qp.data import nse_web as web
from qp.data import official_bhavcopy as official
from qp.data.nse_web import NseBlockedError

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
    second = _Refusing()  # the next scheduled run: a different transport, nothing in memory
    reason = web.block_reason(tmp_path, now=T0 + timedelta(hours=1))
    assert reason is not None
    with pytest.raises(NseBlockedError, match="refused"):
        web.require_not_blocked(tmp_path, now=T0 + timedelta(hours=1))
    assert second.calls == 0


def test_the_cool_down_is_24_hours_and_expires_exactly(tmp_path: Path) -> None:
    assert timedelta(hours=24) == web.REFUSAL_COOL_DOWN
    _refuse(tmp_path)
    just_before = T0 + web.REFUSAL_COOL_DOWN - timedelta(seconds=1)
    assert web.block_reason(tmp_path, now=just_before) is not None
    assert web.block_reason(tmp_path, now=T0 + web.REFUSAL_COOL_DOWN) is None
    web.require_not_blocked(tmp_path, now=T0 + web.REFUSAL_COOL_DOWN)  # does not raise


def test_a_new_refusal_restarts_the_cool_down(tmp_path: Path) -> None:
    _refuse(tmp_path)
    _refuse(tmp_path, when=T0 + timedelta(hours=30))
    assert web.block_reason(tmp_path, now=T0 + timedelta(hours=40)) is not None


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


def test_nothing_clears_a_block_automatically_inside_the_cool_down(tmp_path: Path) -> None:
    _refuse(tmp_path)
    for hours in (1, 6, 12, 23):
        assert web.block_reason(tmp_path, now=T0 + timedelta(hours=hours)) is not None
    assert (tmp_path / STATE).exists()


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
