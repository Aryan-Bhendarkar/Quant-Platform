"""P1-11b: the daily run fetches NSE's REG_IND surveillance file and builds the risk flags."""

import hashlib
import json
import urllib.error
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from pipelines.daily import Outcome, RunContext, run_daily
from pipelines.steps import default_steps
from qp.data import nse_files
from qp.data import nse_web as web
from qp.data import risk_flags as rf
from qp.data.calendar import IST, NseCalendar

PREV, DAY = date(2026, 12, 7), date(2026, 12, 8)  # a Monday and a Tuesday
NOW = datetime(2026, 12, 8, 19, 30, tzinfo=IST)
# The header of the real file (REG_IND211226.csv): the parser requires every flag column.
HEADER = (
    "ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,"
    "Long_Term_Additional_Surveillance_Measure (Long Term ASM),Unsolicited_SMS,"
    "Insolvency_Resolution_Process(IRP),"
    "Short_Term_Additional_Surveillance_Measure (Short Term ASM),Default,ICA,Filler4,Filler5,"
    "Pledge,Add-on_PB,Total Pledge,Social Media Platforms,ESM,Loss making,"
    "The Overall encumbered share in the scrip is more than 50 Percent.,Under BZ/SZ Series,"
    "Company has failed to pay Annual listing fee,Filler12,"
    "Derivative contracts in the scrip to be moved out of F and O,"
    "Filler13,Filler14,Filler15,Filler16"
)


def next_session(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day


def previous_session(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return day


def _line(symbol: str, gsm: str = "100") -> str:
    plain = {"ScripCode": "NA", "Symbol": symbol, "Nse Exclusive": "N", "Status": "A"}
    plain |= {"Series": "EQ", "GSM": gsm}
    return ",".join(
        plain.get(column, "" if column.startswith("Filler") else "100")
        for column in HEADER.split(",")
    )


def csv_body(rows: int = 3200) -> bytes:
    lines = [HEADER, _line("AAA", gsm="1")]
    lines += [_line(f"S{i:04d}") for i in range(rows)]
    return "\n".join(lines).encode()  # the real file has no final newline


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    clock = [1000.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(web, "_state_dir", lambda: tmp_path / "throttle")
    (tmp_path / "throttle").mkdir()
    monkeypatch.setattr(web, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(web, "_wall", lambda: clock[0])
    monkeypatch.setattr(web, "_sleep", sleep)
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    web.reset_run_budget()
    yield
    web.reset_run_budget()


class Archive:
    """Stands in for NSE: a body per file name, or an HTTP status."""

    def __init__(
        self,
        *,
        status: dict[str, int] | None = None,
        body: bytes | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.status = status or {}
        self.body = body
        self.error = error

    def get_json(self, url: str) -> Any:
        raise NotImplementedError

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.calls.append(url)
        name = url.rsplit("/", 1)[-1]
        if self.error:
            raise self.error
        if name in self.status:
            raise urllib.error.HTTPError(url, self.status[name], "no", None, None)  # type: ignore[arg-type]
        body = self.body if self.body is not None else csv_body()
        destination.write_bytes(body)
        return hashlib.sha256(body).hexdigest(), len(body)


def run(data_dir: Path, archive: Archive, session: date = DAY, now: datetime = NOW) -> None:
    nse_files.reg_ind_step(
        data_dir,
        previous_session=previous_session,
        next_session=next_session,
        transport=lambda: web.ThrottledTransport(archive),
        now=lambda: now,
    )(session)


def held(data_dir: Path) -> list[str]:
    return sorted(p.name for p in (data_dir / rf.REG_IND_DIR).glob("*.csv"))


def test_it_fetches_both_sessions_from_the_archive_and_builds_the_flags(tmp_path: Path) -> None:
    archive = Archive()
    run(tmp_path, archive)
    assert archive.calls == [
        "https://nsearchives.nseindia.in/content/cm/REG_IND071226.csv",
        "https://nsearchives.nseindia.in/content/cm/REG_IND081226.csv",
    ]
    assert held(tmp_path) == ["REG_IND071226.csv", "REG_IND081226.csv"]
    built = rf.load(tmp_path)
    assert built.snapshots["as_of"].to_list() == [PREV, DAY]
    assert built.snapshots["valid_from"].to_list() == [DAY, date(2026, 12, 9)]
    assert web.manifest_path(tmp_path).is_file()


def test_a_held_file_is_never_fetched_again(tmp_path: Path) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    folder.mkdir(parents=True)
    (folder / "REG_IND071226.csv").write_bytes(csv_body())  # the owner's own download
    archive = Archive()
    run(tmp_path, archive)
    run(tmp_path, archive)
    assert [u.rsplit("/", 1)[-1] for u in archive.calls] == ["REG_IND081226.csv"]


def test_an_unpublished_file_is_not_a_failure_and_comes_next_run(tmp_path: Path) -> None:
    run(tmp_path, Archive(status={"REG_IND081226.csv": 404}))
    assert held(tmp_path) == ["REG_IND071226.csv"]
    assert web.block_reason(tmp_path) is None
    later = Archive()
    run(tmp_path, later, date(2026, 12, 9), datetime(2026, 12, 9, 19, 30, tzinfo=IST))
    assert "REG_IND081226.csv" in held(tmp_path)


def test_today_is_not_asked_before_18_00(tmp_path: Path) -> None:
    archive = Archive()
    run(tmp_path, archive, now=datetime(2026, 12, 8, 17, 0, tzinfo=IST))
    assert [u.rsplit("/", 1)[-1] for u in archive.calls] == ["REG_IND071226.csv"]


@pytest.mark.leakage
def test_a_file_missing_after_its_day_is_not_usable_before_it_was_seen(tmp_path: Path) -> None:
    """Unpublished on the evening of 9 December, so 9 December cannot have used it."""
    wed = datetime(2026, 12, 9, 19, 30, tzinfo=IST)
    run(tmp_path, Archive(status={"REG_IND081226.csv": 404}), DAY, wed)
    run(tmp_path, Archive(), DAY, wed + timedelta(days=1))
    snaps = rf.load(tmp_path).snapshots.filter(rf.pl.col("as_of") == DAY)
    assert snaps["valid_from"].to_list() == [date(2026, 12, 11)]


@pytest.mark.leakage
def test_a_same_evening_miss_keeps_the_next_session(tmp_path: Path) -> None:
    run(tmp_path, Archive(status={"REG_IND081226.csv": 404}))
    run(tmp_path, Archive(), DAY, NOW + timedelta(hours=2))
    snaps = rf.load(tmp_path).snapshots.filter(rf.pl.col("as_of") == DAY)
    assert snaps["valid_from"].to_list() == [date(2026, 12, 9)]


@pytest.mark.parametrize("status", [401, 403, 429, 451])
def test_a_refusal_is_recorded_and_nothing_more_is_sent(tmp_path: Path, status: int) -> None:
    archive = Archive(status={"REG_IND071226.csv": status})
    run(tmp_path, archive)  # does not raise
    assert len(archive.calls) == 1
    assert web.block_reason(tmp_path)
    run(tmp_path, archive)
    assert len(archive.calls) == 1
    assert held(tmp_path) == []


@pytest.mark.parametrize(
    "body",
    [
        b"<!DOCTYPE html><html>captcha</html>" + b" " * 4000,
        b"\xef\xbb\xbf\r\n  <html>" + b"x" * 4000,
        b'{"error": "denied"}' + b" " * 4000,
        b"short",
    ],
)
def test_a_block_page_is_a_refusal_and_never_stored(tmp_path: Path, body: bytes) -> None:
    archive = Archive(body=body)
    run(tmp_path, archive)
    assert len(archive.calls) == 1
    assert web.block_reason(tmp_path)
    assert held(tmp_path) == []
    assert not list(web.raw_dir(tmp_path).glob("REG_IND*"))


@pytest.mark.parametrize(
    "body",
    [
        csv_body(rows=300),  # far fewer securities than NSE lists
        csv_body(rows=2998),  # 2,999 securities: one under the floor
        csv_body() + b"\nNA,CUT,N,A",  # a row cut off part-way
    ],
)
def test_a_damaged_file_is_rejected_not_stored_and_asked_again(tmp_path: Path, body: bytes) -> None:
    run(tmp_path, Archive(body=body))
    assert held(tmp_path) == []
    assert not list(web.raw_dir(tmp_path).glob("REG_IND*"))
    assert web.block_reason(tmp_path) is None
    run(tmp_path, Archive())
    assert len(held(tmp_path)) == 2


def _swap(old: str, new: str) -> bytes:
    body = csv_body()
    assert old.encode() in body
    return body.replace(old.encode(), new.encode(), 1)


@pytest.mark.parametrize(
    "body",
    [
        _swap(",Pledge,", ",Pledge (new),"),  # a required column renamed
        _swap(",Filler5,", ",ESM,"),  # a duplicate column
        _swap(_line("S0007"), _line("")),  # a row with no symbol
        _swap(_line("S0007"), _line("S0007").replace(",,", ",1,", 1)),  # a filler holds a value
        _swap(_line("S0007"), _line("S0007") + ",1"),  # a row with too many fields
    ],
    ids=["renamed", "duplicate", "no_symbol", "filler", "extra_field"],
)
def test_a_file_the_parser_would_reject_is_never_stored(tmp_path: Path, body: bytes) -> None:
    bad = tmp_path / "REG_IND081226.csv"
    bad.write_bytes(body)
    with pytest.raises(rf.RiskFlagError):
        rf.parse_reg_ind(bad, next_session=next_session)
    run(tmp_path, Archive(body=body))
    assert held(tmp_path) == []
    assert not list(web.raw_dir(tmp_path).glob("REG_IND*"))
    assert web.block_reason(tmp_path) is None
    run(tmp_path, Archive())
    assert len(held(tmp_path)) == 2


def test_a_refusal_that_cannot_be_recorded_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot(*_: object, **__: object) -> None:
        raise web.NseRecordError("not recorded")

    monkeypatch.setattr(web, "record_block", cannot)
    with pytest.raises(web.NseRecordError):
        run(tmp_path, Archive(status={"REG_IND071226.csv": 403}))


def test_a_network_fault_does_not_fail_the_run(tmp_path: Path) -> None:
    archive = Archive(error=urllib.error.URLError("down"))
    run(tmp_path, archive)
    assert len(archive.calls) == 1
    assert web.block_reason(tmp_path) is None


def test_a_spent_budget_leaves_the_file_for_next_run(tmp_path: Path) -> None:
    web.reset_run_budget(1)
    archive = Archive()
    run(tmp_path, archive)
    assert held(tmp_path) == ["REG_IND071226.csv"]


def test_an_unreadable_miss_record_is_an_error_not_ignored(tmp_path: Path) -> None:
    run(tmp_path, Archive())
    (tmp_path / rf.REG_IND_DIR / rf.MISSES).write_text("not json", encoding="utf-8")
    with pytest.raises(rf.RiskFlagError):
        rf.build(tmp_path, next_session=next_session)


def test_the_miss_record_keeps_the_latest_miss(tmp_path: Path) -> None:
    for day in (9, 10):
        run(
            tmp_path,
            Archive(status={"REG_IND081226.csv": 404}),
            DAY,
            datetime(2026, 12, day, 19, 30, tzinfo=IST),
        )
    record = json.loads((tmp_path / rf.REG_IND_DIR / rf.MISSES).read_text(encoding="utf-8"))
    assert record == {"REG_IND081226.csv": "2026-12-10"}


def test_the_step_is_wired_after_the_bhavcopy_and_nothing_waits_for_it(tmp_path: Path) -> None:
    steps = default_steps(tmp_path, official=lambda _: None, risk_flags=lambda _: None)
    names = [s.name for s in steps]
    assert names.index("official_bhavcopy") < names.index("risk_flags")
    assert names.index("market_data") < names.index("risk_flags")
    assert names.index("nse_check") < names.index("risk_flags")
    assert steps[names.index("risk_flags")].needs == ("health_check",)
    assert all("risk_flags" not in s.needs for s in steps)
    assert "risk_flags" not in [s.name for s in default_steps(tmp_path)]


@pytest.mark.leakage
def test_a_rejected_file_is_not_usable_before_the_evening_it_was_rejected(tmp_path: Path) -> None:
    """A damaged file on 9 December, a good one a day later: 9 December had nothing to use."""
    wed = datetime(2026, 12, 9, 19, 30, tzinfo=IST)
    run(tmp_path, Archive(body=csv_body(rows=300)), DAY, wed)
    run(tmp_path, Archive(), DAY, wed + timedelta(days=1))
    snaps = rf.load(tmp_path).snapshots.filter(rf.pl.col("as_of") == DAY)
    assert snaps["valid_from"].to_list() == [date(2026, 12, 11)]


@pytest.mark.leakage
def test_a_same_evening_rejection_keeps_the_next_session(tmp_path: Path) -> None:
    run(tmp_path, Archive(body=csv_body(rows=300)))
    run(tmp_path, Archive(), DAY, NOW + timedelta(hours=2))
    snaps = rf.load(tmp_path).snapshots.filter(rf.pl.col("as_of") == DAY)
    assert snaps["valid_from"].to_list() == [date(2026, 12, 9)]


def daily(data_dir: Path, archive: Archive, now: datetime) -> tuple[Outcome, list[date]]:
    """The whole daily run with the real calendar and flags step; prices are a stand-in."""
    calendar = NseCalendar.load()
    priced: list[date] = []
    flagging = nse_files.reg_ind_step(
        data_dir,
        previous_session=calendar.previous_session,
        next_session=calendar.next_session,
        transport=lambda: web.ThrottledTransport(archive),
        now=lambda: now,
    )
    steps = [
        replace(step, run=priced.append) if step.name == "market_data" else step
        for step in default_steps(data_dir, risk_flags=flagging)
    ]
    context = RunContext(
        data_dir=data_dir,
        now=now,
        calendar=calendar,
        steps=steps,
        max_pending=5,
        notify=lambda _: None,
    )
    return run_daily(context), priced


def test_the_last_session_of_a_year_without_the_next_list_still_runs(tmp_path: Path) -> None:
    archive = Archive()
    outcome, priced = daily(tmp_path, archive, datetime(2026, 12, 31, 20, 0, tzinfo=IST))
    assert outcome.status == "success", outcome.detail
    assert priced == [date(2026, 12, 31)]
    assert len(archive.calls) == 2  # published and fetched; only its usable date is unknown
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)


@pytest.mark.parametrize(
    ("name", "content"),
    [("REG_IND041226.csv", "Symbol,Series\nAAA,EQ\n"), (rf.MISSES, "not json")],
    ids=["damaged_held_file", "unreadable_miss_record"],
)
@pytest.mark.parametrize("status", [None, 404])
def test_a_flags_fault_does_not_fail_the_daily_run(
    tmp_path: Path, name: str, content: str, status: int | None
) -> None:
    run(tmp_path, Archive())
    before = rf.load(tmp_path).snapshots
    (tmp_path / rf.REG_IND_DIR / name).write_text(content, encoding="utf-8")
    missing = {"REG_IND091226.csv": status} if status else {}
    now = datetime(2026, 12, 9, 19, 30, tzinfo=IST)
    outcome, priced = daily(tmp_path, Archive(status=missing), now)
    assert outcome.status == "success", outcome.detail
    assert priced == [date(2026, 12, 9)]
    assert rf.load(tmp_path).snapshots.equals(before)  # the old tables are kept


@pytest.mark.parametrize("fault", [OSError("disk full"), pl.exceptions.ComputeError("bad")])
def test_a_disk_or_polars_fault_does_not_fail_the_daily_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Exception
) -> None:
    def broken(*_: object) -> None:
        raise fault

    monkeypatch.setattr(rf, "save", broken)
    outcome, priced = daily(tmp_path, Archive(), NOW)
    assert outcome.status == "success", outcome.detail
    assert priced == [DAY]


def test_a_refusal_that_cannot_be_recorded_still_fails_the_daily_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot(*_: object, **__: object) -> None:
        raise web.NseRecordError("not recorded")

    monkeypatch.setattr(web, "record_block", cannot)
    outcome, priced = daily(tmp_path, Archive(status={"REG_IND071226.csv": 403}), NOW)
    assert outcome.status == "failed"
    assert priced == [DAY]  # prices were already in


@pytest.mark.parametrize(
    "body",
    [b"not,a,reg_ind\n" * 400, csv_body(rows=300)],
    ids=["another_csv", "cut_off"],
)
def test_a_bad_cached_copy_is_set_aside_not_a_refusal(tmp_path: Path, body: bytes) -> None:
    """A copy another command left in the NSE cache: NSE did not just answer us with it."""
    cache = web.raw_dir(tmp_path)
    cache.mkdir(parents=True)
    (cache / "REG_IND081226.csv").write_bytes(body)
    archive = Archive()
    run(tmp_path, archive)
    assert web.block_reason(tmp_path) is None
    assert not (cache / "REG_IND081226.csv").exists()
    assert [p.read_bytes() for p in (cache / "bad").iterdir()] == [body]
    assert held(tmp_path) == ["REG_IND071226.csv"]
    run(tmp_path, archive, now=NOW + timedelta(hours=2))  # asked again
    assert held(tmp_path) == ["REG_IND071226.csv", "REG_IND081226.csv"]


@pytest.mark.leakage
def test_a_file_fetched_days_after_a_miss_is_dated_from_the_fetch(tmp_path: Path) -> None:
    """Unpublished on Tuesday evening, first fetched on Friday: usable from Monday."""
    run(tmp_path, Archive(status={"REG_IND081226.csv": 404}))
    run(tmp_path, Archive(), DAY, datetime(2026, 12, 11, 19, 30, tzinfo=IST))
    snaps = rf.load(tmp_path).snapshots.filter(rf.pl.col("as_of") == DAY)
    assert snaps["valid_from"].to_list() == [date(2026, 12, 14)]
