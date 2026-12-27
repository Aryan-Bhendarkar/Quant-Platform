"""`qp data circulars prove` and `search` from the command line (P0-18). No network."""

import http.client
import urllib.error
from datetime import datetime
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from typer.testing import CliRunner, Result

from qp import cli
from qp.data import nse_circulars, nse_web
from qp.data.calendar import IST
from test_nse_circulars import NOTE, FakeIndex, entry

TODAY = datetime.now(IST).date()  # the date `prove` and `search` use
YEAR = TODAY.year


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    nse_web.forget_refusal_in_memory()
    return tmp_path


class Echoing:
    """Echoes the window asked for, with no rows; raises `error` from call number `at`."""

    def __init__(self, error: Exception | None = None, at: int = 1) -> None:
        self.error = error
        self.at = at
        self.calls = 0

    def get_json(self, url: str) -> Any:
        self.calls += 1
        if self.error is not None and self.calls >= self.at:
            raise self.error
        query = parse_qs(urlsplit(url).query)
        return {"fromDate": query["fromDate"][0], "toDate": query["toDate"][0], "data": []}


def use(monkeypatch: pytest.MonkeyPatch, transport: Any) -> None:
    monkeypatch.setattr(nse_web, "nse_transport", lambda: transport)


def prove(tmp_path: Path, from_year: int = YEAR) -> Result:
    note = tmp_path / "note.md"
    note.write_text(NOTE, encoding="utf-8")
    args = ["data", "circulars", "prove", "--note", str(note), "--out", str(tmp_path / "proof.md")]
    return CliRunner().invoke(cli.app, [*args, "--from-year", str(from_year)])


def search(tmp_path: Path, *extra: str) -> Result:
    args = ["data", "circulars", "search", "--from-year", str(YEAR), "--out"]
    return CliRunner().invoke(cli.app, [*args, str(tmp_path / "found.md"), *extra])


def test_prove_writes_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeIndex({("01-01-2008", "30-06-2008"): [entry("1", "20080115")]})
    use(monkeypatch, fake)
    result = prove(tmp_path, 2008)
    assert result.exit_code == 0, result.output
    assert len(fake.asked) == len(nse_circulars.half_years(2008, TODAY))
    report = (tmp_path / "proof.md").read_text(encoding="utf-8")
    assert "## Windows" in report and "01-01-2008..30-06-2008" in report


def test_prove_is_gated_by_a_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nse_web.record_block(tmp_path, "website refused", "2030-01-01T00:00:00+00:00")
    transport = Echoing()
    use(monkeypatch, transport)
    result = prove(tmp_path)
    assert result.exit_code == 1 and "Nothing was sent" in result.output
    assert transport.calls == 0
    assert not (tmp_path / "proof.md").exists()


def test_prove_stops_on_a_refusal_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = nse_web.NseBlockedError("HTTP 403", host="www.nseindia.in", status=403)
    transport = Echoing(refusal)
    use(monkeypatch, transport)
    result = prove(tmp_path, YEAR - 1)
    assert result.exit_code == 1 and "Blocked: recorded" in result.output
    assert transport.calls == 1
    assert nse_web.block_reason(tmp_path) is not None
    assert not (tmp_path / "proof.md").exists()


SERVER_ERROR = urllib.error.HTTPError(
    "https://www.nseindia.in/api/circulars", 500, "Internal Server Error", Message(), None
)
FAILURES = [SERVER_ERROR, urllib.error.URLError("down"), http.client.IncompleteRead(b"")]


@pytest.mark.parametrize("error", FAILURES)
@pytest.mark.parametrize("command", ["prove", "search", "search --no-audit"])
def test_an_ordinary_failure_is_reported_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, error: Exception
) -> None:
    transport = Echoing(error)
    use(monkeypatch, transport)
    flags = command.split()[1:]
    result = prove(tmp_path) if command == "prove" else search(tmp_path, *flags)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert "FAILED:" in result.output
    assert transport.calls == 1, "no retry"
    assert nse_web.block_reason(tmp_path) is None, "a 500 is not a refusal"
    assert not list(tmp_path.glob("proof.md")) and not list(tmp_path.glob("found.md"))
