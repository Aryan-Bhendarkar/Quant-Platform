"""P0-22: the daily run fetches the official bhavcopy for the session and the one before it."""

import hashlib
import http.client
import io
import re
import urllib.error
import zipfile
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from pipelines import news as news_module
from pipelines.steps import default_steps
from qp.data import nse_web as web
from qp.data import official_bhavcopy as official
from qp.data.calendar import IST
from qp.data.store import has_day
from qp.data.update import INBOX, MissingDataError, find_in_inbox
from test_prices import NEW_HEADER, NEW_ROW

DAY, NEXT = date(2026, 12, 7), date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 19, 30, tzinfo=IST)


def previous(day: date) -> date:
    return DAY if day == NEXT else date(2026, 12, 4)


def bhavcopy_zip(day: date) -> bytes:
    """A real-looking archive. Stored, not compressed, and padded with rows: the transport refuses
    a body under 2 KB as a probable block page."""
    rows = [
        NEW_ROW.replace("2026-12-07", day.isoformat()).replace(",AAA,", f",S{i:03d},")
        for i in range(40)
    ]
    csv = "\n".join([NEW_HEADER, *rows]) + "\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv", csv)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    clock = [1000.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(web, "_state_dir", lambda: tmp_path / "throttle")
    monkeypatch.setattr(web, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(web, "_wall", lambda: clock[0])
    monkeypatch.setattr(web, "_sleep", sleep)
    web.reset_run_budget()
    yield
    web.reset_run_budget()


class Archive:
    """Stands in for NSE: serves a zip per date, or the failure it was told to."""

    def __init__(
        self,
        *,
        status: dict[str, int] | None = None,
        error: Exception | None = None,
        body: bytes | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.status = status or {}
        self.error = error
        self.body = body

    def get_json(self, url: str) -> Any:
        raise NotImplementedError

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.calls.append(url.rsplit("/", 1)[-1])
        if self.error:
            raise self.error
        for name, code in self.status.items():
            if name in url:
                raise urllib.error.HTTPError(url, code, "no", {}, None)  # type: ignore[arg-type]
        stamp = re.search(r"_(\d{8})_F", url)
        assert stamp
        day = datetime.strptime(stamp.group(1), "%Y%m%d").date()  # noqa: DTZ007
        body = self.body if self.body is not None else bhavcopy_zip(day)
        destination.write_bytes(body)
        return hashlib.sha256(body).hexdigest(), len(body)


def step(data: Path, archive: Archive) -> Any:
    return official.step(
        data, previous_session=previous, transport=lambda: web.ThrottledTransport(archive)
    )


def test_the_previous_session_is_fetched_first_then_the_session(tmp_path: Path) -> None:
    archive = Archive()
    step(tmp_path, archive)(NEXT)
    assert archive.calls == [
        "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip",
        "BhavCopy_NSE_CM_0_0_0_20261208_F_0000.csv.zip",
    ]
    assert has_day(tmp_path, DAY) and has_day(tmp_path, NEXT)
    assert not list((tmp_path / INBOX).glob("*.zip"))  # imported files leave the inbox


def test_a_day_already_stored_costs_no_request(tmp_path: Path) -> None:
    step(tmp_path, Archive())(NEXT)
    again = Archive()
    step(tmp_path, again)(NEXT)
    assert again.calls == []


def test_a_file_already_in_the_inbox_is_imported_without_a_request(tmp_path: Path) -> None:
    folder = tmp_path / INBOX
    folder.mkdir()
    (folder / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip").write_bytes(bhavcopy_zip(DAY))
    archive = Archive()
    step(tmp_path, archive)(NEXT)
    assert archive.calls == ["BhavCopy_NSE_CM_0_0_0_20261208_F_0000.csv.zip"]
    assert has_day(tmp_path, DAY)


def test_a_file_not_yet_published_is_quiet_and_the_other_day_is_still_taken(
    tmp_path: Path,
) -> None:
    archive = Archive(status={"20261208": 404})
    step(tmp_path, archive)(NEXT)
    assert has_day(tmp_path, DAY) and not has_day(tmp_path, NEXT)


def test_a_refusal_writes_the_flag_and_nothing_more_is_sent(tmp_path: Path) -> None:
    archive = Archive(status={"20261207": 403})
    step(tmp_path, archive)(NEXT)  # does not raise: the broker's prices still serve the day
    assert archive.calls == ["BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip"]  # not the other day
    assert (tmp_path / web.BLOCK_FLAG).exists()
    later = Archive()
    step(tmp_path, later)(NEXT)
    assert later.calls == []


def test_the_news_step_and_this_step_share_one_flag() -> None:
    assert news_module.BLOCK_FLAG == web.BLOCK_FLAG == "nse_blocked.txt"


def test_a_flag_written_by_the_news_step_stops_this_step(tmp_path: Path) -> None:
    (tmp_path / news_module.BLOCK_FLAG).write_text("refused\n", encoding="utf-8")
    archive = Archive()
    step(tmp_path, archive)(NEXT)
    assert archive.calls == []


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("slow"),
        urllib.error.URLError("offline"),
        http.client.IncompleteRead(b"x"),
        http.client.RemoteDisconnected("dropped"),
    ],
)
def test_a_network_failure_does_not_fail_the_run(tmp_path: Path, error: Exception) -> None:
    archive = Archive(error=error)
    step(tmp_path, archive)(NEXT)
    assert not has_day(tmp_path, NEXT) and not (tmp_path / web.BLOCK_FLAG).exists()


def test_a_corrupt_download_is_set_aside_and_asked_for_again(tmp_path: Path) -> None:
    bad = Archive(body=b"PK\x03\x04" + b"x" * 4000)
    step(tmp_path, bad)(NEXT)  # does not raise: the broker's prices serve the day
    assert not has_day(tmp_path, DAY)
    assert find_in_inbox(tmp_path, DAY) is None
    # the first day only (the second waits for the next run): its inbox copy and cached copy
    assert len(list((tmp_path / "raw" / "nse" / "bad").glob("*"))) == 2
    good = Archive()
    step(tmp_path, good)(NEXT)  # the next run asks again and gets a good file
    assert (
        has_day(tmp_path, DAY)
        and has_day(tmp_path, NEXT)
        and good.calls[0].endswith("20261207_F_0000.csv.zip")
    )


def test_a_bad_file_the_owner_put_in_the_inbox_fails_loudly(tmp_path: Path) -> None:
    folder = tmp_path / INBOX
    folder.mkdir()
    (folder / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip").write_bytes(
        b"PK\x03\x04" + b"x" * 40
    )
    with pytest.raises(zipfile.BadZipFile):
        step(tmp_path, Archive())(NEXT)


@pytest.mark.parametrize("code", [401, 403, 429, 451])
def test_every_refusal_status_writes_the_flag(tmp_path: Path, code: int) -> None:
    step(tmp_path, Archive(status={"2026": code}))(NEXT)
    assert (tmp_path / web.BLOCK_FLAG).exists()


def test_a_block_page_served_as_200_writes_the_flag(tmp_path: Path) -> None:
    step(tmp_path, Archive(body=b"<html>captcha</html>" * 200))(NEXT)
    assert (tmp_path / web.BLOCK_FLAG).exists()
    assert not has_day(tmp_path, DAY)


def test_a_refusal_on_the_second_day_keeps_the_first(tmp_path: Path) -> None:
    step(tmp_path, Archive(status={"20261208": 429}))(NEXT)
    assert has_day(tmp_path, DAY) and not has_day(tmp_path, NEXT)
    assert (tmp_path / web.BLOCK_FLAG).exists()


def test_a_spent_budget_does_not_fail_the_run(tmp_path: Path) -> None:
    web.reset_run_budget(1)
    archive = Archive()
    step(tmp_path, archive)(NEXT)  # one request is all this run may make
    assert len(archive.calls) == 1 and has_day(tmp_path, DAY)


def test_an_unavailable_first_day_skips_the_second(tmp_path: Path) -> None:
    archive = Archive(error=TimeoutError("offline"))
    step(tmp_path, archive)(NEXT)
    assert len(archive.calls) == 1


def test_a_half_copied_file_left_by_a_dead_run_is_set_aside_not_a_nightly_failure(
    tmp_path: Path,
) -> None:
    step(tmp_path, Archive())(NEXT)  # leaves nothing behind
    cached = tmp_path / "raw" / "nse" / "BhavCopy_NSE_CM_0_0_0_20261209_F_0000.csv.zip"
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(bhavcopy_zip(date(2026, 12, 9)))
    leftover = tmp_path / INBOX / cached.name
    leftover.write_bytes(cached.read_bytes()[:500])  # the copy into the inbox was cut short
    step(tmp_path, Archive())(date(2026, 12, 9))  # does not raise
    assert not leftover.exists() and not cached.exists()
    assert not has_day(tmp_path, date(2026, 12, 9))
    step(tmp_path, Archive())(date(2026, 12, 9))  # the next run asks again and gets it
    assert has_day(tmp_path, date(2026, 12, 9))


def test_a_bad_cached_copy_with_no_inbox_copy_is_set_aside(tmp_path: Path) -> None:
    cached = tmp_path / "raw" / "nse" / "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"PK\x03\x04" + b"x" * 4000)
    step(tmp_path, Archive())(NEXT)  # does not raise; the second day waits for the next run
    assert not cached.exists() and not has_day(tmp_path, DAY)
    step(tmp_path, Archive())(NEXT)
    assert has_day(tmp_path, DAY) and has_day(tmp_path, NEXT)


def test_today_is_not_asked_before_the_close_is_final(tmp_path: Path) -> None:
    morning = datetime(2026, 12, 8, 15, 0, tzinfo=IST)
    archive = Archive()
    official.step(
        tmp_path,
        previous_session=previous,
        transport=lambda: web.ThrottledTransport(archive),
        now=lambda: morning,
    )(NEXT)
    assert archive.calls == ["BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip"]


def test_a_disk_fault_is_not_mistaken_for_a_bad_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: object) -> int:
        raise PermissionError("the store is locked")

    monkeypatch.setattr(official, "update_day", locked)
    with pytest.raises(PermissionError):
        step(tmp_path, Archive())(NEXT)
    assert not (tmp_path / "raw" / "nse" / "bad").exists()  # nothing was moved away


def test_two_files_for_one_day_in_the_inbox_fail_loudly(tmp_path: Path) -> None:
    folder = tmp_path / INBOX
    folder.mkdir()
    for name in ("BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip", "cm07DEC2026bhav.csv.zip"):
        (folder / name).write_bytes(bhavcopy_zip(DAY))
    with pytest.raises(MissingDataError, match="2 files"):
        step(tmp_path, Archive())(NEXT)


def test_an_owner_file_beside_a_different_cached_copy_is_not_set_aside(tmp_path: Path) -> None:
    name = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip"
    (tmp_path / INBOX).mkdir()
    (tmp_path / INBOX / name).write_bytes(b"PK\x03\x04" + b"y" * 4000)  # the owner's, unreadable
    cached = tmp_path / "raw" / "nse" / name
    cached.parent.mkdir(parents=True)
    cached.write_bytes(bhavcopy_zip(DAY))  # an older download of the same name, different bytes
    with pytest.raises(zipfile.BadZipFile):
        step(tmp_path, Archive())(NEXT)
    assert (tmp_path / INBOX / name).exists()


@pytest.mark.parametrize(("hour", "asked"), [(17, False), (18, True), (19, True)])
def test_the_final_close_gate_opens_at_18_00(tmp_path: Path, hour: int, asked: bool) -> None:
    archive = Archive(status={"20261208": 404})
    official.ensure_official(
        tmp_path,
        NEXT,
        transport=lambda: web.ThrottledTransport(archive),
        now=lambda: datetime(2026, 12, 8, hour, 0, tzinfo=IST),
    )
    assert bool(archive.calls) is asked


def test_the_step_sits_before_market_data_and_market_data_waits_for_it(tmp_path: Path) -> None:
    steps = default_steps(tmp_path, official=lambda _: None)
    names = [s.name for s in steps]
    assert names.index("official_bhavcopy") < names.index("market_data")
    market = steps[names.index("market_data")]
    assert "official_bhavcopy" in market.needs
    plain = default_steps(tmp_path)
    assert "official_bhavcopy" not in [s.name for s in plain]
    assert "official_bhavcopy" not in plain[[s.name for s in plain].index("market_data")].needs


# -- the retry of sessions still without their official file (owner decision 2026-12-31) --------


def recheck(data: Path, archive: Archive) -> str | None:
    return official.recheck(
        data, [DAY, NEXT], transport=lambda: web.ThrottledTransport(archive), now=lambda: NOW
    )


def test_a_missing_session_is_asked_for_again(tmp_path: Path) -> None:
    missing = recheck(tmp_path, Archive(status={"20261207": 404}))
    assert missing is not None and "2026-12-07" in missing and "2026-12-08" not in missing
    archive = Archive()
    assert recheck(tmp_path, archive) is None
    assert archive.calls == ["BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv.zip"]


def test_a_retry_never_goes_past_a_refusal(tmp_path: Path) -> None:
    first = Archive(status={"20261208": 403})
    note = recheck(tmp_path, first)
    assert note is not None and "nse-clear" in note and len(first.calls) == 1
    again = Archive()
    assert "nse-clear" in str(recheck(tmp_path, again))
    assert again.calls == []


def test_one_bad_file_does_not_stop_the_older_retries(tmp_path: Path) -> None:
    folder = tmp_path / INBOX
    folder.mkdir()
    (folder / "BhavCopy_NSE_CM_0_0_0_20261208_F_0000.csv.zip").write_bytes(b"not a zip" * 400)
    note = recheck(tmp_path, Archive())
    assert has_day(tmp_path, DAY)
    assert note is not None and "2026-12-08" in note


def test_a_retry_stops_asking_when_nse_cannot_be_reached(tmp_path: Path) -> None:
    archive = Archive(error=urllib.error.URLError("down"))
    note = recheck(tmp_path, archive)
    assert len(archive.calls) == 1
    assert note is not None and "2026-12-07" in note and "2026-12-08" in note
