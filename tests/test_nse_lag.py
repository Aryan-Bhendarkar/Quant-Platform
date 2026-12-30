"""A night on which NSE's bulk quotes had moved past the session is partly verified, not a failure
(ADR 0024), and which closes count as verified. No network: transports are injected.
"""

import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from pipelines.daily import RunContext, run_daily
from pipelines.steps import default_steps
from qp.data.calendar import IST
from qp.data.nse_files import NOTE_LENGTH
from qp.data.nse_mcp import CheckReport, NseMcp, check_closes, close_verification
from qp.data.smartapi import BROKER_SCHEMA
from qp.data.store import import_file, read_prices, write_year
from test_nse_mcp import SESSION, TODAY, Transport, client, envelope, recorded
from test_prices import NEW_HEADER, NEW_ROW, write

SYMBOLS = [f"S{n:02}" for n in range(40)]  # more than the 30 a run re-checks
MOVED_ON = TODAY.isoformat()  # a bulk quote dated after the checked session


class Nse:
    """A fake NSE MCP server. Bulk quotes are dated `quoted` (None: no quotes). `EQ` history
    answers `close` for the asked day; a symbol in `broken` cannot be reached, and with `down`
    nothing can."""

    def __init__(
        self,
        quoted: str | None,
        *,
        close: float | str = 102.4,
        broken: frozenset[str] = frozenset(),
        down: bool = False,
        odd: dict[str, float | str] | None = None,  # symbols whose close differs from `close`
    ) -> None:
        self.quoted, self.close, self.broken, self.down = quoted, close, broken, down
        self.odd = odd or {}
        self.series = "EQ"
        self.history: list[str] = []

    def __call__(self, url: str, body: dict[str, Any]) -> Any:
        tool, asked = body["params"]["name"], body["params"]["arguments"]
        if self.down:
            raise OSError("down")
        if tool == "get_bulk_quote":
            quotes = [
                {"symbol": s, "close": 1.0, "volume": 1, "date": self.quoted}
                for s in asked["symbols"]
                if self.quoted
            ]
            return envelope({"quotes": quotes})
        symbol = asked["symbol"]
        self.history.append(symbol)
        if symbol in self.broken:
            raise OSError("reset")
        row = {"symbol": symbol, "series": self.series, "date": asked["endDate"], "volume": 1500}
        prices = dict.fromkeys(
            ("open", "high", "low", "close", "prevClose"), self.odd.get(symbol, self.close)
        )
        return envelope({"symbol": symbol, "data": [row | prices]})


def api(data: Path, transport: Any) -> NseMcp:
    return NseMcp(None, data_dir=data, transport=transport, sleep=lambda _: None)


def bhavcopy(folder: Path, day: date, symbols: list[str] = SYMBOLS) -> Path:
    """An official file for `day`: every symbol closed at 102.40 on 1500 shares."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = [
        NEW_ROW.replace("2026-12-07,2026-12-07", f"{day},{day}")
        .replace(",AAA,", f",{symbol},")
        .replace(",21.00,21.05,20.50,", ",102.40,21.05,20.50,")
        .replace(",22.00,19.00,", ",200.00,19.00,")
        .replace(",500,", ",1500,")
        for symbol in symbols
    ]
    name = f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv"
    return write(folder / name, NEW_HEADER, *rows)


def evening(data: Path, transport: Any, *, night: date = TODAY, target: date = SESSION) -> Any:
    """The nse_check step on the evening of `night`, checking `target`."""
    steps = default_steps(
        data,
        nse=lambda: api(data, transport),
        etfs=[],
        previous_session=lambda _: target,
        latest=lambda: night,
        now=lambda: datetime(night.year, night.month, night.day, 19, 30, tzinfo=IST),
    )
    return next(s for s in steps if s.name == "nse_check")


def put_report(data: Path, day: str, **content: Any) -> None:
    folder = data / "checks" / "nse_mcp"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.json").write_text(json.dumps(content), encoding="utf-8")


def report_of(data: Path, day: date = SESSION) -> dict[str, Any]:
    return json.loads((data / "checks" / "nse_mcp" / f"{day}.json").read_text(encoding="utf-8"))


def two_skipped(data: Path) -> None:
    for day in ("2030-01-01", "2030-01-02"):
        put_report(data, day, status="skipped")


def stored(data: Path, symbols: list[str] = SYMBOLS) -> None:
    import_file(bhavcopy(data / "files", SESSION, symbols), data)


# --- the exempt night --------------------------------------------------------------------------


@pytest.mark.leakage
def test_a_night_where_nse_moved_on_is_degraded_and_does_not_fail(tmp_path: Path) -> None:
    two_skipped(tmp_path)  # any other non-pass would be the third and fail the run
    stored(tmp_path)
    step = evening(tmp_path, Nse(MOVED_ON))
    note = step.run(TODAY)
    assert step.note_means == "degraded"
    assert note.startswith(f"{SESSION}: only partly verified, not a pass")
    assert "30 of 40 daily symbols confirmed" in note
    assert "1 partly verified session(s) in a row" in note
    report = report_of(tmp_path)
    assert (report["status"], report["lag_problem"], report["lag_only"]) == (
        "incomplete",
        True,
        True,
    )
    assert (report["checked"], report["unverified"], report["mismatches"]) == (30, [], {})
    assert len(report["confirmed"]) == 30
    assert report["bulk_past"] is True


@pytest.mark.leakage
@pytest.mark.parametrize(
    "transport",
    [
        Nse(MOVED_ON, broken=frozenset(SYMBOLS)),  # nothing confirmed
        Nse(None),  # no bulk quotes at all: not proof that NSE moved on
        Nse("2030-01-02"),  # bulk quotes are behind the session, not past it
        Nse(MOVED_ON, down=True),  # skipped
    ],
    ids=["nothing-confirmed", "no-quotes", "stale-quotes", "unreachable"],
)
def test_every_other_non_pass_still_counts(tmp_path: Path, transport: Nse) -> None:
    two_skipped(tmp_path)
    stored(tmp_path)
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, transport).run(TODAY)
    assert report_of(tmp_path)["lag_only"] is False


@pytest.mark.leakage
def test_one_sampled_close_left_unverified_by_an_error_still_counts(tmp_path: Path) -> None:
    """Under the 10 % share that an ordinary check tolerates, but the night is not exempt."""
    stored(tmp_path)
    first = Nse(MOVED_ON)
    evening(tmp_path, first).run(TODAY)
    two_skipped(tmp_path)
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON, broken=frozenset({first.history[-1]}))).run(TODAY)
    report = report_of(tmp_path)
    assert (report["checked"], len(report["unverified"]), report["lag_only"]) == (29, 1, False)


@pytest.mark.leakage
def test_a_mismatch_on_a_moved_on_night_is_suspect_and_fails(tmp_path: Path) -> None:
    stored(tmp_path)
    with pytest.raises(RuntimeError, match="differ from NSE"):
        evening(tmp_path, Nse(MOVED_ON, close=99.0)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["status"], report["lag_only"]) == ("suspect", False)


@pytest.mark.leakage
def test_a_moved_on_night_does_not_clear_a_suspect_session(tmp_path: Path) -> None:
    stored(tmp_path)
    put_report(tmp_path, SESSION.isoformat(), status="suspect", mismatches={"S00": [102.4, 99.0]})
    with pytest.raises(RuntimeError, match="still suspect"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    assert report_of(tmp_path)["status"] == "suspect"


@pytest.mark.leakage
@pytest.mark.parametrize("close", [float("nan"), "NaN", float("inf")], ids=["nan", "text", "inf"])
def test_a_non_finite_nse_close_confirms_nothing(tmp_path: Path, close: float | str) -> None:
    two_skipped(tmp_path)
    stored(tmp_path)
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON, close=close)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["checked"], len(report["unverified"]), report["lag_only"]) == (0, 30, False)
    assert (report["confirmed"], report["mismatches"]) == ({}, {})


@pytest.mark.leakage
@pytest.mark.parametrize("mine", [float("nan"), float("inf"), None], ids=["nan", "inf", "null"])
@pytest.mark.parametrize("theirs", [102.4, float("inf")], ids=["finite", "inf"])
@pytest.mark.parametrize("quoted", [MOVED_ON, SESSION.isoformat()], ids=["history", "bulk"])
def test_a_non_finite_stored_close_is_unverified(
    tmp_path: Path, mine: float | None, theirs: float, quoted: str
) -> None:
    frame = pl.DataFrame(
        {"symbol": ["AAA"], "close": [mine], "volume": [1500]},
        schema={"symbol": pl.String, "close": pl.Float64, "volume": pl.Int64},
    )
    report = check_closes(api(tmp_path, Nse(quoted, close=theirs)), frame, SESSION)
    assert (report.checked, report.confirmed, report.mismatches) == (0, {}, {})
    assert report.unverified == ["AAA"]


@pytest.mark.leakage
def test_a_gutted_store_is_not_exempt(tmp_path: Path) -> None:
    """40 daily symbols in scope, closes held for 3 of them: confirming all 3 proves little."""
    two_skipped(tmp_path)
    import_file(bhavcopy(tmp_path / "files", date(2030, 1, 2)), tmp_path)  # no file for SESSION
    broker_rows(tmp_path, SYMBOLS[:3])
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["checked"], report["in_scope"], report["lag_only"]) == (3, 40, False)


@pytest.mark.leakage
@pytest.mark.parametrize("accepted", [38, 40], ids=["all-but-two", "all"])
def test_a_mostly_owner_accepted_night_is_not_exempt(tmp_path: Path, accepted: int) -> None:
    two_skipped(tmp_path)
    stored(tmp_path)
    reasons = {symbol: "checked by hand" for symbol in SYMBOLS[:accepted]}
    (tmp_path / "checks" / "nse_mcp" / "accepted.json").write_text(
        json.dumps({SESSION.isoformat(): reasons}), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["checked"], report["lag_only"]) == (40 - accepted, False)


def test_a_small_scope_confirmed_in_full_is_exempt(tmp_path: Path) -> None:
    two_skipped(tmp_path)
    stored(tmp_path, ["AAA", "BBB", "CCC"])
    note = evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    assert "3 of 3 daily symbols confirmed" in note


@pytest.mark.leakage
@pytest.mark.parametrize(("checked", "lag_only"), [(0, False), (29, False), (30, True)])
def test_an_exempt_night_needs_the_whole_sample(checked: int, lag_only: bool) -> None:
    report = CheckReport(
        SESSION, checked=checked, lag_problem=True, bulk_past=True, in_scope=250, held=250
    )
    assert report.lag_only is lag_only
    assert not replace(report, in_scope=0).lag_only  # an unknown scope exempts nothing


def test_broker_rows_are_sampled_in_the_session_order(tmp_path: Path) -> None:
    """A broker-fallback night: every row is a priority row. The sample is not the first 30."""
    frame = pl.DataFrame({"symbol": SYMBOLS, "close": [102.4] * 40, "volume": [1500] * 40})

    def sample(session: date) -> list[str]:
        nse = Nse("2030-01-09")
        check_closes(api(tmp_path, nse), frame, session, priority=SYMBOLS)
        return nse.history

    first = sample(SESSION)
    assert len(first) == 30 and sorted(first) != SYMBOLS[:30]
    assert sample(SESSION) == first  # a rerun checks the same sample
    assert set(sample(date(2030, 1, 4))) != set(first)


def test_a_bulk_quote_match_is_recorded_as_confirmed() -> None:
    held = pl.DataFrame({"symbol": ["AAA"], "close": [102.4], "volume": [1500]})
    report = check_closes(
        client(Transport({"get_bulk_quote": recorded("bulk_quote")})), held, SESSION
    )
    assert (report.status, report.confirmed) == ("ok", {"AAA": 102.4})


# --- a day with most closes missing -------------------------------------------------------------

FULL = [f"F{n:03}" for n in range(250)]
DAY_BEFORE = date(2030, 1, 2)


def full_day_before(data: Path) -> None:
    import_file(bhavcopy(data / "files", DAY_BEFORE, FULL), data)


@pytest.mark.leakage
def test_a_short_bhavcopy_is_not_exempt(tmp_path: Path) -> None:
    """3 rows where the day before had 250: confirming all 3 of them proves little."""
    two_skipped(tmp_path)
    full_day_before(tmp_path)
    stored(tmp_path, FULL[:3])
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["held"], report["in_scope"], report["lag_only"]) == (3, 250, False)


@pytest.mark.leakage
def test_a_broker_night_holding_30_of_250_is_not_exempt(tmp_path: Path) -> None:
    """A whole sample is confirmed, and 220 closes are not there at all."""
    two_skipped(tmp_path)
    full_day_before(tmp_path)
    broker_rows(tmp_path, FULL[:30])
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    report = report_of(tmp_path)
    assert (report["checked"], report["held"], report["in_scope"]) == (30, 30, 250)
    assert report["lag_only"] is False


def test_a_full_day_after_a_full_day_is_exempt(tmp_path: Path) -> None:
    two_skipped(tmp_path)
    full_day_before(tmp_path)
    stored(tmp_path, FULL)
    assert "30 of 250 daily symbols" in evening(tmp_path, Nse(MOVED_ON)).run(TODAY)


@pytest.mark.leakage
def test_with_no_bhavcopy_the_scope_is_unknown_and_nothing_is_exempt(tmp_path: Path) -> None:
    two_skipped(tmp_path)
    broker_rows(tmp_path, SYMBOLS)
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON)).run(TODAY)
    assert (report_of(tmp_path)["in_scope"], report_of(tmp_path)["lag_only"]) == (0, False)


@pytest.mark.leakage
@pytest.mark.parametrize(("held", "lag_only"), [(224, False), (225, True)])
def test_an_exempt_night_needs_nine_closes_in_ten(held: int, lag_only: bool) -> None:
    report = CheckReport(
        SESSION, checked=30, lag_problem=True, bulk_past=True, in_scope=250, held=held
    )
    assert report.lag_only is lag_only


# --- a suspect session stays suspect -----------------------------------------------------------

LATER = date(2030, 1, 20)  # a run on a later day: a sample is enough to pass


def suspect(data: Path, *symbols: str) -> None:
    mismatches = {symbol: [99.0, 102.4] for symbol in symbols}
    put_report(data, SESSION.isoformat(), status="suspect", mismatches=mismatches)


def later_run(data: Path, nse: Nse) -> Any:
    return evening(data, nse, night=LATER).run(TODAY)


def rewrite(data: Path, rows: pl.DataFrame) -> None:
    write_year(data, SESSION.year, rows)


@pytest.mark.leakage
@pytest.mark.parametrize("why", ["fetch-error", "inf", "nan", "stored-inf", "no-row"])
def test_a_suspect_close_that_cannot_be_confirmed_stays_suspect(tmp_path: Path, why: str) -> None:
    """One unverified close in 31 passes an ordinary check: it must not clear the session."""
    stored(tmp_path)
    suspect(tmp_path, "S00")
    nse = Nse(MOVED_ON)
    if why == "fetch-error":
        nse = Nse(MOVED_ON, broken=frozenset({"S00"}))
    elif why in ("inf", "nan"):
        nse = Nse(MOVED_ON, odd={"S00": float(why)})
    elif why == "stored-inf":
        close = pl.when(pl.col("symbol") == "S00").then(float("inf")).otherwise("close")
        rewrite(tmp_path, read_prices(tmp_path).with_columns(close.alias("close")))
    else:
        rewrite(tmp_path, read_prices(tmp_path).filter(pl.col("symbol") != "S00"))
    with pytest.raises(RuntimeError, match=r"still suspect.*S00"):
        later_run(tmp_path, nse)
    report = report_of(tmp_path)
    assert (report["status"], list(report["mismatches"])) == ("suspect", ["S00"])
    assert not close_verification(tmp_path, SESSION, ["S00"]).verified
    assert not close_verification(tmp_path, SESSION, ["S01"]).verified


@pytest.mark.leakage
def test_a_second_mismatch_does_not_drop_the_first(tmp_path: Path) -> None:
    stored(tmp_path)
    suspect(tmp_path, "S00")
    sampled = check_closes(
        api(tmp_path, Nse(MOVED_ON)),
        read_prices(tmp_path).select("symbol", "close", "volume"),
        SESSION,
    ).confirmed
    other = next(symbol for symbol in sampled if symbol != "S00")  # one the sample takes
    both = Nse(MOVED_ON, broken=frozenset({"S00"}), odd={other: 99.0})
    with pytest.raises(RuntimeError, match="still suspect"):
        later_run(tmp_path, both)
    assert set(report_of(tmp_path)["mismatches"]) == {"S00", other}


@pytest.mark.leakage
def test_the_owner_can_accept_a_suspect_symbol_that_has_no_row(tmp_path: Path) -> None:
    stored(tmp_path)
    suspect(tmp_path, "GONE")
    with pytest.raises(RuntimeError, match=r"still suspect.*GONE"):
        later_run(tmp_path, Nse(MOVED_ON))
    (tmp_path / "checks" / "nse_mcp" / "accepted.json").write_text(
        json.dumps({SESSION.isoformat(): {"GONE": "delisted; checked by hand"}}), encoding="utf-8"
    )
    later_run(tmp_path, Nse(MOVED_ON))
    report = report_of(tmp_path)
    assert (report["status"], report["accepted"]) == (
        "sampled",
        {"GONE": "delisted; checked by hand"},
    )


def test_a_suspect_symbol_outside_the_daily_scope_is_still_checked(tmp_path: Path) -> None:
    """Importing the session's bhavcopy can move a symbol out of the daily list."""
    stored(tmp_path)
    broker_rows(tmp_path, ["ZZZ"])
    suspect(tmp_path, "ZZZ")
    later_run(tmp_path, Nse(MOVED_ON))
    report = report_of(tmp_path)
    assert report["status"] == "sampled" and "ZZZ" in report["confirmed"]
    assert (report["held"], report["in_scope"]) == (40, 40)  # ZZZ is not counted


@pytest.mark.leakage
def test_the_step_rechecks_the_symbols_that_differed_first(tmp_path: Path) -> None:
    """Fails if the step passes no `required` symbols: this one is not in the session's sample."""
    stored(tmp_path)
    sample = Nse(MOVED_ON)
    later_run(tmp_path, sample)
    left_out = next(symbol for symbol in SYMBOLS if symbol not in sample.history)
    suspect(tmp_path, left_out)
    again = Nse(MOVED_ON)
    later_run(tmp_path, again)
    assert again.history[0] == left_out
    assert report_of(tmp_path)["status"] == "sampled"


# --- the look-back and the count of partly verified sessions -----------------------------------

DAYS = [date(2030, 1, d) for d in (1, 2, 3, 4, 7, 8, 9, 10)]


def nights(data: Path, kinds: str) -> list[str]:
    """Run one evening per letter (s: skipped, l: lag, p: passing), returning what each said:
    the note, "" for none, or "failed"."""
    said = []
    for kind, target, night in zip(kinds, DAYS, DAYS[1:], strict=False):
        import_file(bhavcopy(data / "files", target), data)
        transport = Nse(night.isoformat(), down=kind == "s")
        step = evening(data, transport, night=night, target=target)
        if kind == "p":  # a run on a later day, not a normal night: a sample passes
            step = evening(data, transport, night=date(2030, 1, 20), target=target)
        try:
            said.append(step.run(night) or "")
        except RuntimeError:
            said.append("failed")
    return said


@pytest.mark.leakage
def test_lag_nights_do_not_reset_the_count(tmp_path: Path) -> None:
    said = nights(tmp_path, "slsls")
    assert said[:4].count("failed") == 0
    assert said[4] == "failed"


@pytest.mark.leakage
@pytest.mark.parametrize("kinds", ["sll", "lls", "slsl", "lllll", "spls"])
def test_lag_nights_do_not_count_towards_the_three(tmp_path: Path, kinds: str) -> None:
    assert "failed" not in nights(tmp_path, kinds)


def test_partly_verified_sessions_are_counted_since_the_last_pass(tmp_path: Path) -> None:
    said = nights(tmp_path, "lplsl")
    assert "1 partly verified session(s) in a row" in said[0]
    assert "1 partly verified session(s) in a row" in said[2]  # the pass started it again
    assert "2 partly verified session(s) in a row" in said[4]  # a skipped night did not


def test_from_the_fifth_partly_verified_session_the_note_asks_for_a_look(tmp_path: Path) -> None:
    said = nights(tmp_path, "llllsll")
    assert "failed" not in said
    assert not any("NEEDS A LOOK" in note for note in said[:5])  # 4 partly verified, 1 skipped
    assert "5 partly verified session(s) in a row" in said[5]
    # the skipped night did not fully pass either, so it is in the number of sessions
    assert said[5].endswith("NEEDS A LOOK: the cross-check has not fully passed for 6 sessions")
    assert said[6].endswith("has not fully passed for 7 sessions")
    assert all(len(note) <= NOTE_LENGTH for note in said)


@pytest.mark.leakage
def test_reports_written_before_the_rule_still_count(tmp_path: Path) -> None:
    for day in ("2030-01-01", "2030-01-02"):
        put_report(tmp_path, day, status="incomplete", lag_problem=True, checked=30)
    stored(tmp_path)
    with pytest.raises(RuntimeError, match="3 sessions"):
        evening(tmp_path, Nse(MOVED_ON, down=True)).run(TODAY)


# --- many nights through the real daily run ----------------------------------------------------


def test_lag_nights_complete_and_keep_storing_until_a_mismatch_stops_the_run(
    tmp_path: Path,
) -> None:
    sessions = [date(2030, 1, d) for d in (4, 7, 8, 9, 10, 11, 14, 15, 16, 17)]
    nightly, bad, after = sessions[1:-2], sessions[-2], sessions[-1]
    flagged: list[date] = []
    alerts: list[str] = []
    import_file(bhavcopy(tmp_path / "files", sessions[0]), tmp_path)

    class Calendar:
        def __init__(self, latest: date) -> None:
            self.latest = latest

        def last_completed_session(self, now: datetime) -> date:
            return self.latest

        def sessions_between(self, done: date, latest: date) -> list[date]:
            return [d for d in sessions if done < d <= latest]

        def next_session(self, day: date) -> date:
            return sessions[sessions.index(day) + 1]

    def run_on(night: date, transport: Nse) -> Any:
        bhavcopy(tmp_path / "inbox", night)
        steps = default_steps(
            tmp_path,
            nse=lambda: api(tmp_path, transport),
            etfs=[],
            previous_session=lambda day: sessions[sessions.index(day) - 1],
            latest=lambda: night,
            now=lambda: datetime(night.year, night.month, night.day, 19, 30, tzinfo=IST),
            risk_flags=flagged.append,  # type: ignore[arg-type]
        )
        healthy = [replace(s, run=lambda _: None) if s.name == "health_check" else s for s in steps]
        return run_daily(
            RunContext(
                data_dir=tmp_path,
                now=datetime(night.year, night.month, night.day, 19, 30, tzinfo=IST),
                calendar=Calendar(night),  # type: ignore[arg-type]
                steps=healthy,
                max_pending=5,
                notify=alerts.append,
            )
        )

    for count, night in enumerate(nightly, start=1):
        target = sessions[sessions.index(night) - 1]
        outcome = run_on(night, Nse(night.isoformat()))
        assert outcome.status == "success", outcome.detail
        said = (
            f"nse_check degraded: {target}: only partly verified, not a pass: 30 of 40 daily "
            "symbols confirmed"
        )
        assert said in outcome.detail
        assert f"{count} partly verified session(s) in a row" in outcome.detail
        assert len(alerts) == count and said in alerts[-1]
        warned = f"NEEDS A LOOK: the cross-check has not fully passed for {count} sessions"
        assert (warned in alerts[-1]) is (count >= 5)
    assert flagged == nightly
    assert set(read_prices(tmp_path)["date"]) == set(sessions[:-2])

    outcome = run_on(bad, Nse(bad.isoformat(), close=99.0))
    assert outcome.status == "failed" and "differ from NSE" in outcome.detail
    assert "failed" in alerts[-1] and "differ from NSE" in alerts[-1]
    # later nights stop on the same session: neither a repeat nor an unreachable NSE clears it
    for transport in (Nse(after.isoformat(), close=99.0), Nse(after.isoformat(), down=True)):
        outcome = run_on(after, transport)
        assert outcome.status == "failed" and "still suspect" in outcome.detail
    assert flagged == nightly


# --- which closes are verified -----------------------------------------------------------------


def broker_rows(data: Path, symbols: list[str], close: float = 102.4) -> None:
    columns = {name: pl.Series(name, [None] * len(symbols), t) for name, t in BROKER_SCHEMA.items()}
    frame = pl.DataFrame(columns).with_columns(
        pl.Series("date", [SESSION] * len(symbols), pl.Date),
        pl.Series("symbol", symbols, pl.String),
        pl.lit("EQ").alias("series"),
        pl.lit(close).alias("close"),
        pl.lit(1500, pl.Int64).alias("volume"),
    )
    target = data / "prices_broker" / f"year={SESSION.year}" / "prices.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(target)


@pytest.mark.leakage
def test_official_bhavcopy_closes_are_verified_without_a_check(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA", "BBB"])
    result = close_verification(tmp_path, SESSION, ["AAA", "BBB"])
    assert (result.verified, result.unverified) == (True, {})
    assert close_verification(tmp_path, SESSION).verified  # every close held


@pytest.mark.leakage
def test_a_third_party_close_is_not_verified(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA"])
    rows = read_prices(tmp_path).with_columns(pl.lit("tejhq").alias("source"))
    write_year(tmp_path, SESSION.year, rows)
    assert list(close_verification(tmp_path, SESSION, ["AAA"]).unverified) == ["AAA"]


@pytest.mark.leakage
def test_missing_closes_are_never_verified(tmp_path: Path) -> None:
    assert not close_verification(tmp_path, SESSION).verified  # nothing held
    stored(tmp_path, ["AAA"])
    assert not close_verification(tmp_path, SESSION, []).verified
    result = close_verification(tmp_path, SESSION, ["AAA", "GONE"])
    assert (result.verified, list(result.unverified)) == (False, ["GONE"])


@pytest.mark.leakage
def test_a_broker_close_is_verified_only_if_the_check_confirmed_it(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA"])  # so the run has a day to choose its symbols from
    held = [f"B{n:02}" for n in range(40)]
    broker_rows(tmp_path, held)
    assert not close_verification(tmp_path, SESSION, held[:1]).verified  # no check yet
    steps = default_steps(
        tmp_path,
        nse=lambda: api(tmp_path, Nse(MOVED_ON)),
        etfs=held,
        previous_session=lambda _: SESSION,
        latest=lambda: TODAY,
        now=lambda: datetime(2030, 1, 6, 19, 30, tzinfo=IST),
    )
    next(s for s in steps if s.name == "nse_check").run(TODAY)
    result = close_verification(tmp_path, SESSION, held)
    # 30 of the 40 broker rows (and no more) were sampled: the rest were never compared
    assert not result.verified
    assert len(result.unverified) == 10
    confirmed = sorted(set(held) - set(result.unverified))
    assert close_verification(tmp_path, SESSION, confirmed).verified
    broker_rows(tmp_path, held, close=110.0)  # the stored close is no longer the confirmed one
    assert not close_verification(tmp_path, SESSION, confirmed).verified


@pytest.mark.leakage
@pytest.mark.parametrize("close", [float("nan"), float("inf")], ids=["nan", "inf"])
def test_a_non_finite_close_is_never_verified(tmp_path: Path, close: float) -> None:
    stored(tmp_path, ["AAA"])
    rows = read_prices(tmp_path).with_columns(pl.lit(close).alias("close"))
    write_year(tmp_path, SESSION.year, rows)  # even as the official bhavcopy's row
    broker_rows(tmp_path, ["BBB"], close=close)
    put_report(tmp_path, SESSION.isoformat(), status="ok", confirmed={"BBB": close})
    assert list(close_verification(tmp_path, SESSION).unverified) == ["AAA", "BBB"]
    broker_rows(tmp_path, ["BBB"])  # a finite stored close beside a non-finite confirmed one
    assert "BBB" in close_verification(tmp_path, SESSION, ["BBB"]).unverified


@pytest.mark.leakage
def test_a_suspect_or_unreadable_report_verifies_nothing(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA"])
    put_report(tmp_path, SESSION.isoformat(), status="suspect", mismatches={"BBB": [1.0, 2.0]})
    result = close_verification(tmp_path, SESSION, ["AAA"])
    assert not result.verified and "suspect" in result.unverified["AAA"]
    (tmp_path / "checks" / "nse_mcp" / f"{SESSION}.json").write_text("{broken", encoding="utf-8")
    assert not close_verification(tmp_path, SESSION, ["AAA"]).verified


def test_an_official_be_close_is_verified(tmp_path: Path) -> None:
    file = bhavcopy(tmp_path / "files", SESSION, ["AAA"])
    file.write_text(file.read_text(encoding="utf-8").replace(",EQ,", ",BE,"), encoding="utf-8")
    import_file(file, tmp_path)
    assert close_verification(tmp_path, SESSION, ["AAA"]).verified


def test_a_be_close_is_checked_on_its_own_history(tmp_path: Path) -> None:
    held = pl.DataFrame({"symbol": ["AAA"], "close": [102.4], "volume": [1500]})
    nse = Nse(None)
    nse.series = "BE"
    report = check_closes(api(tmp_path, nse), held, SESSION)
    assert list(report.confirmed) == ["AAA"]


def test_two_series_on_one_day_confirm_nothing(tmp_path: Path) -> None:
    held = pl.DataFrame({"symbol": ["AAA"], "close": [102.4], "volume": [1500]})
    nse = Nse(None)

    def two(url: str, body: dict[str, Any]) -> Any:
        if body["params"]["name"] != "get_stock_history":
            return nse(url, body)
        asked = body["params"]["arguments"]
        row = {"symbol": "AAA", "date": asked["endDate"], "volume": 1500}
        rows = [
            row | {"series": s} | dict.fromkeys(("open", "high", "low", "close", "prevClose"), c)
            for s, c in (("BE", 95.0), ("EQ", 102.4))
        ]
        return envelope({"symbol": "AAA", "data": rows})

    report = check_closes(api(tmp_path, two), held, SESSION)
    assert report.unverified == ["AAA"] and not report.confirmed and not report.mismatches


def test_a_symbol_with_two_rows_and_no_eq_is_not_verified(tmp_path: Path) -> None:
    file = bhavcopy(tmp_path / "files", SESSION, ["AAA"])
    text = file.read_text(encoding="utf-8").replace(",EQ,", ",BE,")
    header, row = text.strip().split("\n")
    file.write_text("\n".join([header, row, row.replace(",BE,", ",BZ,")]) + "\n", encoding="utf-8")
    import_file(file, tmp_path)
    assert not close_verification(tmp_path, SESSION, ["AAA"]).verified
