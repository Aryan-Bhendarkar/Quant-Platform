"""Fetching a named list of NSE files: right URLs, cache first, stop when refused."""

import hashlib
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from qp.data import nse_web as web
from qp.data.nse_files import fetch_all, url_for

OLD = "cm30MAY2005bhav.csv.zip"
NEW = "BhavCopy_NSE_CM_0_0_0_20260112_F_0000.csv.zip"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    now = [1000.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(web, "_state_dir", lambda: tmp_path)
    monkeypatch.setattr(web, "_monotonic", lambda: now[0])
    monkeypatch.setattr(web, "_wall", lambda: now[0])
    monkeypatch.setattr(web, "_sleep", sleep)
    web.reset_run_budget()
    yield
    web.reset_run_budget()


class Fake:
    def __init__(self, fail: int | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def get_json(self, url: str) -> Any:
        raise NotImplementedError

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.calls.append(url)
        if self.fail:
            raise urllib.error.HTTPError(url, self.fail, "no", {}, None)  # type: ignore[arg-type]
        body = b"PK\x03\x04" + b"x" * 4000
        destination.write_bytes(body)
        return hashlib.sha256(body).hexdigest(), len(body)


def test_the_archive_urls() -> None:
    assert url_for(OLD).endswith("/content/historical/EQUITIES/2005/MAY/" + OLD)
    assert url_for(NEW).endswith("/content/cm/" + NEW)


@pytest.mark.parametrize("entry", ["notes.txt", "https://example.net/a.zip", "../x.zip"])
def test_anything_else_is_refused(entry: str) -> None:
    with pytest.raises(ValueError, match="NSE URL"):
        url_for(entry)


def test_a_held_file_is_not_requested_again(tmp_path: Path) -> None:
    fake = Fake()
    transport = web.ThrottledTransport(fake)
    first = fetch_all(transport, [OLD], tmp_path, tmp_path / "in")
    fetch_all(transport, [OLD], tmp_path, tmp_path / "in")
    assert len(fake.calls) == 1
    assert first.saved == [tmp_path / "in" / OLD]


def test_a_missing_file_is_recorded_and_the_list_goes_on(tmp_path: Path) -> None:
    result = fetch_all(web.ThrottledTransport(Fake(404)), [OLD, NEW], tmp_path, tmp_path / "in")
    assert len(result.not_found) == 2
    assert result.saved == []


def test_a_refusal_stops_the_list(tmp_path: Path) -> None:
    fake = Fake(403)
    with pytest.raises(web.NseBlockedError):
        fetch_all(web.ThrottledTransport(fake), [OLD, NEW], tmp_path, tmp_path / "in")
    assert len(fake.calls) == 1


def test_a_spent_budget_reports_what_is_left(tmp_path: Path) -> None:
    web.reset_run_budget(1)
    result = fetch_all(web.ThrottledTransport(Fake()), [OLD, NEW], tmp_path, tmp_path / "in")
    assert result.left == [NEW]
    assert len(result.saved) == 1
