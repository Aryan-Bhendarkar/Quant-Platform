"""P1-11b: the daily run fetches NSE's REG_IND surveillance file and builds the risk flags."""

import hashlib
import json
import shutil
import urllib.error
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pytest

from pipelines.daily import Outcome, RunContext, run_daily
from pipelines.steps import default_steps
from qp.data import nse_files, official_bhavcopy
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
    # the 7 December file was first fetched on the evening of the 8th: never usable on the 8th
    assert built.snapshots["valid_from"].to_list() == [date(2026, 12, 9), date(2026, 12, 9)]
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


def daily(
    data_dir: Path, archive: Archive, now: datetime, calendar: NseCalendar | None = None
) -> tuple[Outcome, list[date]]:
    """The whole daily run with the real calendar and flags step; prices are a stand-in."""
    calendar = calendar or NseCalendar.load()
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
    real = NseCalendar.load()  # without 2027, whether or not its list has been added since
    calendar = replace(real, holidays={y: d for y, d in real.holidays.items() if y < 2027})
    now = datetime(2026, 12, 31, 20, 0, tzinfo=IST)
    outcome, priced = daily(tmp_path, archive, now, calendar)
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


def evening(day: int) -> datetime:
    return datetime(2026, 12, day, 19, 30, tzinfo=IST)


def usable_from(data_dir: Path, source: str) -> date:
    snaps = rf.load(data_dir).snapshots.filter(pl.col("source") == source)
    (found,) = snaps["valid_from"].to_list()
    assert isinstance(found, date)
    return found


def drop(data_dir: Path, name: str, body: bytes | None = None) -> None:
    """The owner files one by hand."""
    folder = data_dir / rf.REG_IND_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(body or csv_body())


@pytest.mark.leakage
@pytest.mark.parametrize(
    "first",
    [
        Archive(status={"REG_IND081226.csv": 503}),
        Archive(error=urllib.error.URLError("down")),
        Archive(status={"REG_IND081226.csv": 403}),
        None,
    ],
    ids=["http_503", "network_fault", "cleared_refusal", "laptop_off"],
)
def test_a_file_first_fetched_late_is_dated_from_the_fetch(
    tmp_path: Path, first: Archive | None
) -> None:
    """Published on Tuesday 8th, first in hand on Wednesday evening: usable from Thursday."""
    if first is not None:
        run(tmp_path, first)
        web.clear_block(tmp_path)
    assert "REG_IND081226.csv" not in held(tmp_path)
    run(tmp_path, Archive(), date(2026, 12, 9), evening(9))
    assert usable_from(tmp_path, "REG_IND081226.csv") == date(2026, 12, 10)
    flags = rf.load(tmp_path)
    calendar = {"next_session": next_session, "previous_session": previous_session}
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 9), **calendar)
    run(tmp_path, Archive(), date(2026, 12, 10), evening(10))  # later runs do not move the date
    assert usable_from(tmp_path, "REG_IND081226.csv") == date(2026, 12, 10)


def test_history_the_owner_drops_in_by_hand_keeps_its_own_date(tmp_path: Path) -> None:
    run(tmp_path, Archive())
    drop(tmp_path, "REG_IND041226.csv")  # Friday, before the nightly download began
    run(tmp_path, Archive(), date(2026, 12, 9), evening(9))
    assert usable_from(tmp_path, "REG_IND041226.csv") == PREV
    run(tmp_path, Archive(), date(2026, 12, 10), evening(10))
    assert usable_from(tmp_path, "REG_IND041226.csv") == PREV


@pytest.mark.leakage
@pytest.mark.parametrize("status", [403, 503, 404])
def test_a_missed_night_filled_by_hand_is_dated_from_when_it_was_seen(
    tmp_path: Path, status: int
) -> None:
    run(tmp_path, Archive(status={"REG_IND071226.csv": status, "REG_IND081226.csv": status}))
    drop(tmp_path, "REG_IND081226.csv")
    run(tmp_path, Archive(), date(2026, 12, 11), evening(11))  # Friday
    assert usable_from(tmp_path, "REG_IND081226.csv") == date(2026, 12, 14)


@pytest.mark.leakage
def test_a_revision_dropped_in_later_is_dated_from_when_it_was_seen(tmp_path: Path) -> None:
    drop(tmp_path, "REG_IND041226.csv")
    run(tmp_path, Archive())
    drop(tmp_path, "REG_IND041226 (1).csv", csv_body().replace(b"S0007", b"NEWCO"))
    run(tmp_path, Archive(), date(2026, 12, 9), evening(9))
    assert usable_from(tmp_path, "REG_IND041226.csv") == PREV
    assert usable_from(tmp_path, "REG_IND041226 (1).csv") == date(2026, 12, 10)
    drop(tmp_path, "REG_IND031226.csv")  # older history is still history after that
    run(tmp_path, Archive(), date(2026, 12, 10), evening(10))
    assert usable_from(tmp_path, "REG_IND031226.csv") == date(2026, 12, 4)


@pytest.mark.leakage
def test_a_file_an_earlier_command_downloaded_is_dated_from_that_download(tmp_path: Path) -> None:
    """No first-held record, but the NSE manifest says when we downloaded these very bytes."""
    name = "REG_IND041226.csv"
    transport = web.ThrottledTransport(Archive())
    copy = web.fetch(transport, f"{nse_files.ARCHIVE}/cm/{name}", tmp_path, now=evening(7))
    folder = tmp_path / rf.REG_IND_DIR
    folder.mkdir(parents=True)
    shutil.copyfile(copy, folder / name)
    archive = Archive(body=csv_body(rows=3300))
    run(tmp_path, archive)
    assert usable_from(tmp_path, name) == DAY


def test_a_file_removed_and_dropped_in_again_is_dated_afresh(tmp_path: Path) -> None:
    run(tmp_path, Archive())
    (tmp_path / rf.REG_IND_DIR / "REG_IND071226.csv").unlink()
    run(tmp_path, Archive(), date(2026, 12, 9), evening(9))
    drop(tmp_path, "REG_IND071226.csv", csv_body(rows=3300))
    run(tmp_path, Archive(), date(2026, 12, 10), evening(10))
    assert usable_from(tmp_path, "REG_IND071226.csv") == date(2026, 12, 11)


@pytest.mark.parametrize("content", ["not json", "[]", '{"files": {"REG_IND081226.csv": 5}}'])
def test_an_unreadable_first_held_record_is_an_error_not_ignored(
    tmp_path: Path, content: str
) -> None:
    run(tmp_path, Archive())
    (tmp_path / rf.REG_IND_DIR / rf.FIRST_HELD).write_text(content, encoding="utf-8")
    with pytest.raises(rf.RiskFlagError, match="do not delete it"):  # that would backdate files
        rf.build(tmp_path, next_session=next_session)


@pytest.mark.leakage
@pytest.mark.parametrize("name", ["REG_IND041226.csv", "REG_IND071226.csv"])
def test_a_file_overwritten_in_place_is_dated_from_when_the_change_was_seen(
    tmp_path: Path, name: str
) -> None:
    """History saved by hand, or our own download: the new content was not in hand before."""
    drop(tmp_path, "REG_IND041226.csv")
    run(tmp_path, Archive())
    first = usable_from(tmp_path, name)
    drop(tmp_path, name)  # the same content again is not a change
    run(tmp_path, Archive(), date(2026, 12, 9), evening(9))
    assert usable_from(tmp_path, name) == first
    drop(tmp_path, name, csv_body(rows=3300))
    run(tmp_path, Archive(), date(2026, 12, 10), evening(10))
    assert usable_from(tmp_path, name) == date(2026, 12, 11)


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_fault_on_one_file_does_not_skip_the_next(tmp_path: Path, status: int) -> None:
    archive = Archive(status={"REG_IND071226.csv": status})
    run(tmp_path, archive)
    assert len(archive.calls) == 2
    assert held(tmp_path) == ["REG_IND081226.csv"]


def flags_step(data_dir: Path) -> tuple[str, str]:
    with duckdb.connect(str(data_dir / "state.duckdb"), read_only=True) as con:
        row = con.execute(
            "select status, detail from run_steps where step = 'risk_flags'"
        ).fetchone()
    assert row is not None
    return row[0], row[1]


@pytest.mark.parametrize(
    ("archive", "stray", "words"),
    [
        (Archive(), "REG_IND081226 final.csv", "RiskFlagError"),
        (Archive(status={"REG_IND081226.csv": 503}), None, "2026-12-08: unavailable"),
        (Archive(status={"REG_IND081226.csv": 403}), None, "2026-12-08: blocked"),
        (Archive(body=csv_body(rows=300)), None, "2026-12-08: rejected"),
        (Archive(status={"REG_IND071226.csv": 404}), None, "2026-12-07: not_published"),
    ],
    ids=["fault", "unavailable", "blocked", "rejected", "previous_never_published"],
)
def test_a_flags_fault_is_recorded_and_reported_but_not_as_ok(
    tmp_path: Path, archive: Archive, stray: str | None, words: str
) -> None:
    if stray:
        drop(tmp_path, stray)
    outcome, priced = daily(tmp_path, archive, NOW)
    assert outcome.status == "success", outcome.detail
    assert priced == [DAY]
    status, detail = flags_step(tmp_path)
    assert status == "degraded"
    assert words in detail
    assert "risk_flags" in outcome.detail and words in outcome.detail


@pytest.mark.parametrize("missing", [{}, {"REG_IND081226.csv": 404}], ids=["both", "not_yet"])
def test_a_normal_night_is_ok(tmp_path: Path, missing: dict[str, int]) -> None:
    outcome, _ = daily(tmp_path, Archive(status=missing), NOW)
    assert flags_step(tmp_path) == ("ok", "")
    assert "risk_flags" not in outcome.detail


def test_a_refused_night_notes_both_steps_and_still_takes_the_prices(tmp_path: Path) -> None:
    """One mechanism, two meanings: the blocked bhavcopy step passes (the broker's prices serve
    the day), the flags step is degraded. One request in all, over two runs."""
    calendar = NseCalendar.load()
    archive = Archive(error=urllib.error.HTTPError("u", 403, "no", None, None))  # type: ignore[arg-type]
    priced: list[date] = []
    for day in (8, 10):  # the second run has two sessions pending
        web.forget_refusal_in_memory()
        steps = default_steps(
            tmp_path,
            official=official_bhavcopy.step(
                tmp_path,
                previous_session=calendar.previous_session,
                transport=lambda: web.ThrottledTransport(archive),
                now=lambda day=day: evening(day),  # type: ignore[misc]
            ),
            risk_flags=nse_files.reg_ind_step(
                tmp_path,
                previous_session=calendar.previous_session,
                next_session=calendar.next_session,
                transport=lambda: web.ThrottledTransport(archive),
                now=lambda day=day: evening(day),  # type: ignore[misc]
            ),
        )
        steps = [replace(s, run=priced.append) if s.name == "market_data" else s for s in steps]
        sent: list[str] = []
        outcome = run_daily(
            RunContext(
                data_dir=tmp_path,
                now=evening(day),
                calendar=calendar,
                steps=steps,
                max_pending=5,
                notify=sent.append,
            )
        )
        assert outcome.status == "success", outcome.detail
        for text in (outcome.detail, *sent):
            assert text.count("official_bhavcopy: blocked") == 1
            assert "risk_flags degraded: REG_IND" in text
    assert len(archive.calls) == 1
    assert priced == [date(2026, 12, day) for day in (8, 9, 10)]
    with duckdb.connect(str(tmp_path / "state.duckdb"), read_only=True) as con:
        rows = con.execute(
            "select distinct step, status from run_steps "
            "where step in ('official_bhavcopy', 'market_data', 'risk_flags') order by step"
        ).fetchall()
    assert rows == [("market_data", "ok"), ("official_bhavcopy", "ok"), ("risk_flags", "degraded")]


def test_a_session_caught_up_later_and_still_not_published_is_degraded(tmp_path: Path) -> None:
    """Tuesday's file still missing on Wednesday evening is not a file that is merely late."""
    step = nse_files.reg_ind_step(
        tmp_path,
        previous_session=previous_session,
        next_session=next_session,
        transport=lambda: web.ThrottledTransport(Archive(status={"REG_IND081226.csv": 404})),
        now=lambda: evening(9),
    )
    assert step(DAY) == "REG_IND 2026-12-08: not_published"


def test_the_step_note_is_cut_to_the_same_length_as_the_bhavcopy_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise OSError("x" * 5000)

    monkeypatch.setattr(rf, "save", broken)
    outcome, _ = daily(tmp_path, Archive(), NOW)
    status, detail = flags_step(tmp_path)
    assert status == "degraded"
    assert len(detail) == nse_files.NOTE_LENGTH == official_bhavcopy.NOTE_LENGTH == 300
    assert detail in outcome.detail


@pytest.mark.parametrize("fault", ["held_file", "record"])
def test_after_a_flags_fault_the_step_leaves_no_name_reading_clear(
    tmp_path: Path, fault: str
) -> None:
    run(tmp_path, Archive())
    ask = {"names": {"gsm_stage"}, "universe": {"S0000"}}
    calendar = {"next_session": next_session, "previous_session": previous_session}
    after = next_session(DAY)
    assert rf.flagged_symbols(rf.load(tmp_path), after, **ask, **calendar) == set()
    name = "REG_IND081226 (1).csv" if fault == "held_file" else rf.FIRST_HELD
    (tmp_path / rf.REG_IND_DIR / name).write_text("broken", encoding="utf-8")
    run(tmp_path, Archive())
    with pytest.raises(rf.FlagsUnavailable, match="known to be bad"):
        rf.flagged_symbols(rf.load(tmp_path), after, **ask, **calendar)


def test_the_step_says_so_when_the_flags_can_neither_be_marked_nor_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(tmp_path, Archive())
    (tmp_path / rf.REG_IND_DIR / "REG_IND081226 (1).csv").write_text("broken", encoding="utf-8")
    real_unlink = Path.unlink

    def no_write(*_: object) -> None:
        raise OSError("disk full")

    def no_delete(path: Path, missing_ok: bool = False) -> None:
        if path.name == rf.SNAPSHOTS_FILE.name:
            raise PermissionError("in use")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(rf, "write_json", no_write)
    monkeypatch.setattr(Path, "unlink", no_delete)
    step = nse_files.reg_ind_step(
        tmp_path,
        previous_session=previous_session,
        next_session=next_session,
        transport=lambda: web.ThrottledTransport(Archive()),
        now=lambda: NOW,
    )
    assert step(DAY).startswith(rf.UNPROTECTED)
    with pytest.raises(rf.RiskFlagError, match=rf.UNPROTECTED):
        nse_files.rebuild(tmp_path, next_session=next_session, now=NOW)
