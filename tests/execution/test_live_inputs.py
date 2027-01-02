"""The practice account's live data (P1-13, piece 3), on synthetic data only."""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from exec_helpers import CONFIG, COSTS

from pipelines import paper, practice
from pipelines.paper import InputsUnavailable, LiveInputs, ex_dates
from qp.data import corporate_actions, risk_flags
from qp.data.bhavcopy import SCHEMA
from qp.data.calendar import IST, NseCalendar
from qp.data.store import write_year
from qp.risk.gate import BLOCKING_FLAGS
from qp.validation.holdout import HoldoutError

ROOT = Path(__file__).resolve().parents[2]
_READ_RECORDED = corporate_actions.read_recorded
CALENDAR = NseCalendar.load()
LAST = date(2026, 12, 24)
TRADE = date(2026, 12, 28)
DAYS = [*CALENDAR.sessions_between(date(2026, 1, 1), LAST)]
SHARES = ["AAA", "BBB"]
NAMES = [*SHARES, "LIQUIDBEES", "NIFTYBEES"]
HELD = frozenset({"AAA", "LIQUIDBEES"})


def _run_as(name: str, code: str, **names: object) -> dict[str, object]:
    """Run `code` as if it lived in the file `name`: the holdout guard judges callers by file."""
    scope: dict[str, object] = dict(names)
    exec(compile(code, str(ROOT / name), "exec"), scope)  # noqa: S102
    return scope


class AsDailyRun:
    """A `LiveInputs` called from an operational file; `raw` is the instance itself."""

    def __init__(self, raw: LiveInputs) -> None:
        self.raw = raw

    def _call(self, method: str, *args: object) -> Any:
        scope = _run_as("pipelines/steps.py", "out = f(*a)", f=getattr(self.raw, method), a=args)
        return scope["out"]

    def session(self, *args: object) -> Any:
        return self._call("session", *args)

    def atr(self, *args: object) -> Any:
        return self._call("atr", *args)

    def context(self, *args: object) -> Any:
        return self._call("context", *args)


def live(data: Path, **changes: Any) -> AsDailyRun:
    given: dict[str, Any] = {
        "data_dir": data,
        "calendar": CALENDAR,
        "config": CONFIG,
        "wanted": frozenset(NAMES),
        "running_share": Decimal("0.6"),
        "pending_sessions": 0,
        "alert": lambda _: None,
        **changes,
    }
    scope = _run_as("pipelines/steps.py", "made = cls(**kw)", cls=LiveInputs, kw=given)
    return AsDailyRun(scope["made"])  # type: ignore[arg-type]


def close_of(symbol: str, n: int) -> float:
    step = {"AAA": 0.01, "BBB": 0.02, "NIFTYBEES": 0.005, "LIQUIDBEES": 0.0}[symbol]
    return 100.0 * (1 + step * (1 if n % 2 else -1))


def prices(
    data: Path, days: list[date], *, drop: tuple[tuple[str, date], ...] = (), **scale: Any
) -> None:
    """Official rows. `scale` is symbol -> (ex-date, factor): prices from the ex-date on are
    multiplied by it, as a split shows in as-traded prices."""
    rows = []
    for n, day in enumerate(days):
        for symbol in NAMES:
            if (symbol, day) in drop:
                continue
            close = close_of(symbol, n)
            if symbol in scale and day >= scale[symbol][0]:
                close *= scale[symbol][1]
            rows.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "series": "EQ",
                    "isin": f"IN-{symbol}",
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": 1000,
                    "source": "nse_manual",
                }
            )
    for year in {day.year for day in days}:
        kept = [r for r in rows if r["date"].year == year]
        frame = pl.DataFrame(
            {name: pl.Series(name, [r.get(name) for r in kept], t) for name, t in SCHEMA.items()}
        )
        write_year(data, year, frame)


def actions(
    data: Path,
    rows: list[tuple[str, str, date]],
    *,
    got: date | None = LAST,
    first: date = date(2026, 1, 1),
    last: date = date(2027, 1, 31),
) -> None:
    """One NSE corporate-action CSV of (symbol, purpose, ex-date), downloaded on `got`."""
    name = f"CF-CA-equities-{first:%d-%m-%Y}-to-{last:%d-%m-%Y}.csv"
    folder = data / "raw" / "corporate_actions" / "equity"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["SYMBOL", "SERIES", "PURPOSE", "FACE VALUE", "EX-DATE"])
        for symbol, purpose, ex in rows:
            writer.writerow([symbol, "EQ", purpose, "10", f"{ex:%d-%b-%Y}"])
    manifest = data / "raw" / "manifest_manual.csv"
    path = f"raw/corporate_actions/equity/{name}"
    held = manifest.read_text(encoding="utf-8").splitlines()[1:] if manifest.exists() else []
    held = [line for line in held if not line.startswith(f"{path},")]
    if got is not None:
        when = datetime(got.year, got.month, got.day, 18, 0, tzinfo=IST).isoformat()
        held.append(f"{path},{when}")
    manifest.write_text("\n".join(["path,retrieved_at", *held, ""]), encoding="utf-8")


def recorded(data: Path, monkeypatch: pytest.MonkeyPatch, *rows: tuple[str, date, str]) -> None:
    """The hand-recorded actions are these (symbol, ex-date, purpose)."""
    path = data / "corporate_actions_recorded.csv"
    body = "".join(f"{s},{d},{purpose},test\n" for s, d, purpose in rows)
    path.write_text(f"symbol,ex_date,purpose,evidence\n{body}", encoding="utf-8")
    monkeypatch.setattr(paper.corporate_actions, "read_recorded", lambda: _READ_RECORDED(path))


def flags(data: Path, symbols: list[str], flagged: tuple[str, ...] = ()) -> None:
    rows = pl.DataFrame(
        [(s, "gsm_stage", "1", TRADE, LAST, "REG_IND241226.csv") for s in flagged],
        schema=risk_flags.ROW_SCHEMA,
        orient="row",
    )
    snapshots = pl.DataFrame(
        {
            "as_of": [LAST],
            "valid_from": [TRADE],
            "source": ["REG_IND241226.csv"],
            "symbols": [symbols],
            "flags": [sorted(BLOCKING_FLAGS)],
            "digest": [risk_flags._digest(rows)],
        },
        schema=risk_flags.SNAPSHOT_SCHEMA,
    )
    risk_flags.save(risk_flags.RiskFlags(rows, snapshots), data)


def labels(data: Path) -> None:
    reference = data / "reference"
    (reference / "security_master").mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "security_id": [f"id-{s}" for s in SHARES],
            "symbol": SHARES,
            "isin": [f"INE00000000{n}" for n in range(2)],
            "valid_from": [date(2000, 1, 1)] * 2,
            "valid_to": pl.Series([None, None], dtype=pl.Date),
            "as_of": [date(2000, 1, 1)] * 2,
        }
    ).write_parquet(reference / "security_master" / "symbol_history.parquet")
    pl.DataFrame(
        {"symbol": SHARES, "isin": [f"INE00000000{n}" for n in range(2)], "sector": ["IT", "Bank"]}
    ).write_parquet(reference / "sectors.parquet")


@pytest.fixture(autouse=True)
def no_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real overrides name tickers the synthetic security master does not have."""
    empty = tmp_path / "overrides.csv"
    empty.write_text("symbol,sector,from,to\n", encoding="utf-8")
    monkeypatch.setattr(paper.sectors, "OVERRIDES_FILE", empty)
    recorded(tmp_path, monkeypatch)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    prices(tmp_path, DAYS)
    actions(tmp_path, [("BBB", "Dividend - Rs 2 Per Share", TRADE)])
    flags(tmp_path, SHARES, flagged=("BBB",))
    labels(tmp_path)
    return tmp_path


def context(data: Path, symbols: frozenset[str] = HELD, **changes: Any) -> Any:
    return live(data, **changes).context(LAST, TRADE, symbols)


def test_the_evening_context_is_filled(data: Path) -> None:
    market = context(data)
    assert (market.trade_date, market.last_session) == (TRADE, LAST)
    assert (market.pending_sessions, market.unchecked_sessions) == (0, 0)
    assert set(market.quotes) == set(NAMES)
    assert market.quotes["AAA"].session == LAST
    assert market.check.reason("AAA") is None
    assert market.instruments["AAA"].sector == "IT"
    assert market.instruments["NIFTYBEES"].cap == Decimal("0.6")
    assert market.instruments["LIQUIDBEES"].cap is None
    assert market.flags is not None
    assert (market.flags.universe, market.flags.flagged) == (frozenset(SHARES), {"BBB"})
    assert market.atr["AAA"] > 0
    assert market.covariance is not None and market.covariance.session == LAST
    assert set(market.covariance.symbols) == {"AAA", "BBB", "NIFTYBEES"}
    assert market.ex_dates == {"BBB"}
    assert market.running_share == Decimal("0.6")


def test_the_session_has_bars_and_a_check(data: Path) -> None:
    day = live(data).session(LAST, HELD)
    assert day.session == LAST
    assert day.bars["AAA"].isin == "IN-AAA"
    assert day.bars["AAA"].ratio == 1
    assert day.check.reason("AAA") is None
    assert day.merged == frozenset()


def test_a_split_is_the_ratio_and_does_not_shake_atr_or_covariance(data: Path) -> None:
    before = context(data)
    prices(data, DAYS, AAA=(LAST, 0.2))
    actions(data, [("AAA", "Face Value Split From Rs 10/- To Rs 2/-", LAST)])
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 5
    after = context(data)
    assert after.atr["AAA"] == pytest.approx(before.atr["AAA"] * 0.2, rel=0.05)
    assert before.covariance is not None and after.covariance is not None

    def var(c: Any) -> float:
        i = c.symbols.index("AAA")
        return float(c.matrix[i][i])

    assert var(after.covariance) == pytest.approx(var(before.covariance))


def test_a_split_that_cannot_be_read_stops_the_settlement(data: Path) -> None:
    actions(data, [("AAA", "Face Value Split", LAST)])
    with pytest.raises(InputsUnavailable, match="AAA"):
        live(data).session(LAST, HELD)


@pytest.mark.parametrize(
    "file",
    [
        {"got": None},  # no record of when it arrived
        {"got": date(2026, 12, 1)},  # stale
        {"got": TRADE},  # known only after the decision day
        {"last": LAST},  # does not reach the trade date
    ],
)
def test_ex_dates_not_covered_stops_the_evening(data: Path, file: dict[str, Any]) -> None:
    for held in (data / "raw" / "corporate_actions" / "equity").glob("*.csv"):
        held.unlink()  # the fixture's file would cover the day
    actions(data, [], **file)
    with pytest.raises(InputsUnavailable, match="ex-date"):
        context(data)


def test_no_action_files_stops_the_evening(tmp_path: Path) -> None:
    prices(tmp_path, DAYS)
    with pytest.raises(InputsUnavailable, match="ex-date"):
        context(tmp_path)
    with pytest.raises(InputsUnavailable):
        live(tmp_path).session(LAST, HELD)


def test_a_covered_day_with_no_action_has_no_ex_dates(data: Path) -> None:
    actions(data, [])
    assert context(data).ex_dates == frozenset()


def test_a_session_with_no_prices_is_not_settled_or_trusted(data: Path) -> None:
    with pytest.raises(InputsUnavailable, match="no prices"):
        live(data).session(TRADE, HELD)
    actions(data, [], got=TRADE)
    market = live(data).context(TRADE, date(2026, 12, 29), HELD)
    assert market.unchecked_sessions is None
    assert not market.quotes


def test_a_calendar_that_cannot_answer_leaves_unchecked_unknown(data: Path) -> None:
    class Short(NseCalendar):
        def previous_session(self, before: date) -> date:
            if before < date(2026, 12, 22):
                raise paper.CalendarError("no list")
            return super().previous_session(before)

    short = Short(CALENDAR.holidays, CALENDAR.special_sessions)
    assert context(data, calendar=short).unchecked_sessions is None


def test_pending_sessions_are_passed_as_given(data: Path) -> None:
    assert context(data, pending_sessions=None).pending_sessions is None


def test_missing_flags_are_unknown(data: Path) -> None:
    (data / risk_flags.SNAPSHOTS_FILE).unlink()
    assert context(data).flags is None


def test_a_name_not_in_the_flag_file_is_not_clear(data: Path) -> None:
    flags(data, ["AAA"])
    found = context(data).flags
    assert found is not None
    assert found.universe == {"AAA"}


def test_missing_sectors_are_unknown(data: Path) -> None:
    (data / "reference" / "sectors.parquet").unlink()
    alerts: list[str] = []
    market = context(data, alert=alerts.append)
    assert market.instruments["AAA"].sector is None
    assert any("sector" in a for a in alerts)


def test_bands_come_from_the_trade_dates_list(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = []

    def load(_: Path, day: date) -> dict[str, Decimal]:
        asked.append(day)
        return {"AAA": Decimal("0.1")}

    monkeypatch.setattr(paper.price_bands, "load", load)
    assert context(data).bands == {"AAA": Decimal("0.1")}
    assert asked == [TRADE]


def test_unreadable_bands_are_unknown(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def load(_: Path, __: date) -> dict[str, Decimal]:
        raise paper.price_bands.PriceBandError("cut short")

    monkeypatch.setattr(paper.price_bands, "load", load)
    assert context(data).bands == {}


def test_a_stuck_holding_keeps_its_last_volatility(data: Path) -> None:
    before = context(data).covariance
    prices(data, DAYS, drop=(("AAA", LAST),))
    after = context(data).covariance
    assert before is not None and after is not None
    i, j = before.symbols.index("AAA"), after.symbols.index("AAA")
    # its estimate as of its last priced session, not one filled in with the others' returns
    assert after.matrix[j][j] == pytest.approx(before.matrix[i][i], rel=0.05)
    assert after.matrix[j][j] > 0


@pytest.mark.leakage
def test_nothing_after_the_day_changes_what_is_seen(data: Path) -> None:
    first = context(data)
    later = [*DAYS, TRADE]
    prices(data, later, AAA=(TRADE, 7.0))
    assert context(data) == first


def test_a_merged_holding_is_named_once_it_is_known(data: Path) -> None:
    folder = data / "reference" / "security_master"
    pl.DataFrame(
        {
            "security_id": ["id-AAA", "id-BBB"],
            "status": ["merged", "merged"],
            "status_from": [LAST, TRADE],
            "delisted_on": [LAST, TRADE],
            "as_of": [date(2000, 1, 1)] * 2,
        }
    ).write_parquet(folder / "securities.parquet")
    pl.DataFrame(
        schema={
            "security_id": pl.String,
            "name": pl.String,
            "valid_from": pl.Date,
            "valid_to": pl.Date,
            "as_of": pl.Date,
        }
    ).write_parquet(folder / "name_history.parquet")
    assert live(data).session(LAST, frozenset(SHARES)).merged == {"AAA"}


@pytest.mark.leakage
@pytest.mark.parametrize("name", ["research/notebook.py", "src/qp/features/x.py"])
def test_research_cannot_reach_recent_data_through_the_live_inputs(data: Path, name: str) -> None:
    with pytest.raises(HoldoutError):
        _run_as(
            name,
            "cls(d, c, k, w, s, 0, a)",
            cls=LiveInputs,
            d=data,
            c=CALENDAR,
            k=CONFIG,
            w=frozenset(),
            s=Decimal("0.6"),
            a=print,
        )
    with pytest.raises(HoldoutError):
        _run_as(name, "read(d, t, c)", read=ex_dates, d=data, t=TRADE, c=CALENDAR)


def test_the_practice_account_runs_an_evening_on_these_inputs(data: Path, tmp_path: Path) -> None:
    alerts: list[str] = []
    acct = practice.account(tmp_path, "live")
    practice.start(acct, "test", datetime(2026, 12, 1, tzinfo=IST))
    now = datetime(2026, 12, 24, 19, 30, tzinfo=IST)
    inputs = live(data, alert=alerts.append)
    with practice.open_oms(
        acct,
        CONFIG,
        COSTS,
        alerts.append,
        previous_session=CALENDAR.previous_session,
        clock=lambda: now,
    ) as oms:
        given = (oms, [LAST], inputs.raw, CALENDAR.next_session, lambda *_: {"NIFTYBEES": 100})
        with pytest.raises(HoldoutError):  # a caller handed the instance gets nothing
            _run_as("research/notebook.py", "f(*a)", f=practice.advance, a=given)
        scope = _run_as("pipelines/steps.py", "out = f(*a)", f=practice.advance, a=given)
        evening = scope["out"]
    assert [(o.symbol, o.status) for o in evening.orders] == [("NIFTYBEES", "open")], alerts


def test_a_split_in_a_hand_filed_file_with_no_download_record_still_counts(data: Path) -> None:
    """The oldest files have no manifest row: they prove no coverage, but their actions happened."""
    prices(data, DAYS, AAA=(LAST, 0.2))
    old = data / "raw" / "corporate_actions" / "equity" / "old.csv"
    old.write_text(
        "SYMBOL,SERIES,PURPOSE,FACE VALUE,EX-DATE\n"
        f"AAA,EQ,Face Value Split From Rs 10/- To Rs 2/-,10,{LAST:%d-%b-%Y}\n",
        encoding="utf-8",
    )
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 5


# -- one input must not wedge the account -----------------------------------------------------

SPLIT = "Face Value Split From Rs 10/- To Rs 2/-"  # five new shares for one


def test_a_bad_price_on_a_name_not_held_skips_only_that_name(data: Path) -> None:
    prices(data, DAYS, BBB=(LAST, 0.0))
    alerts: list[str] = []
    assert "BBB" not in live(data, alert=alerts.append).session(LAST, HELD).bars
    assert any("BBB" in a for a in alerts)
    market = context(data)
    assert "BBB" not in market.quotes
    assert market.covariance is not None
    assert "BBB" not in market.covariance.symbols
    assert "AAA" in market.covariance.symbols
    with pytest.raises(InputsUnavailable, match="BBB"):  # held: booking would be a guess
        live(data).session(LAST, HELD | {"BBB"})


def test_a_bonus_of_something_else_is_not_an_unreadable_bonus(data: Path) -> None:
    actions(data, [("AAA", "Bonus NCRPS 4:1", LAST)])
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1


@pytest.mark.parametrize(
    "rows",
    [["Face Value Split"], [SPLIT, "Face Value Split From Rs 10/- To Rs 5/-"]],
    ids=["unreadable", "conflicting"],
)
def test_a_recorded_row_the_prices_show_gets_past_bad_nse_rows(
    data: Path, monkeypatch: pytest.MonkeyPatch, rows: list[str]
) -> None:
    prices(data, DAYS, AAA=(LAST, 0.2))
    actions(data, [("AAA", purpose, LAST) for purpose in rows])
    with pytest.raises(InputsUnavailable, match="AAA"):
        live(data).session(LAST, HELD)
    recorded(data, monkeypatch, ("AAA", LAST, SPLIT))
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 5


# -- no phantom split -------------------------------------------------------------------------


def test_the_newest_covering_file_wins(data: Path) -> None:
    older = {"got": date(2026, 12, 22), "last": date(2026, 12, 31)}
    actions(data, [("AAA", SPLIT, LAST)], **older)  # withdrawn: the newer file does not list it
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1


@pytest.mark.parametrize(
    ("purpose", "moved"),
    [(SPLIT, 1.0), (SPLIT, 0.5), ("Bonus 1:3", 1.0)],
    ids=["price flat", "wrong ratio", "small bonus, price flat"],
)
def test_a_ratio_the_price_contradicts_is_not_booked(
    data: Path, purpose: str, moved: float
) -> None:
    prices(data, DAYS, AAA=(LAST, moved))
    actions(data, [("AAA", purpose, LAST)])
    with pytest.raises(InputsUnavailable, match=r"AAA.*contradicts"):
        live(data).session(LAST, HELD)


def test_a_phantom_split_is_cleared_by_a_no_action_row(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions(data, [("AAA", SPLIT, LAST)])
    recorded(data, monkeypatch, ("AAA", LAST, "NO ACTION"))
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1


def test_a_split_like_move_with_no_action_stops_a_held_name_until_said(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prices(data, DAYS, AAA=(LAST, 0.5))
    with pytest.raises(InputsUnavailable, match=r"AAA.*no action"):
        live(data).session(LAST, HELD)
    assert live(data).session(LAST, frozenset()).bars["AAA"].ratio == 1  # not held
    recorded(data, monkeypatch, ("AAA", LAST, "NO ACTION"))  # a real crash
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1
    recorded(data, monkeypatch, ("AAA", LAST, "Face Value Split From Rs 10/- To Rs 5/-"))
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 2  # a split NSE's file lacks


# -- who may ask ------------------------------------------------------------------------------


@pytest.mark.leakage
def test_a_caller_handed_the_inputs_gets_nothing(data: Path) -> None:
    inputs = live(data).raw
    calls: list[tuple[Any, tuple[Any, ...]]] = [
        (inputs.session, (LAST, HELD)),
        (inputs.atr, (LAST,)),
        (inputs.context, (LAST, TRADE, HELD)),
        (inputs._adjusted, (NAMES, LAST, pl.DataFrame())),
        (inputs._merged, (HELD, LAST)),
        (inputs._history, ()),
        (inputs._instruments, (HELD, LAST)),
        (inputs._flags, (TRADE, HELD)),
        (inputs._bands, (TRADE,)),
        (paper._rows, (data, NAMES, DAYS[0], LAST)),
        (paper._actions_covering, (data, LAST, CALENDAR)),
    ]
    for function, args in calls:
        with pytest.raises(HoldoutError):
            _run_as("research/notebook.py", "f(*a)", f=function, a=args)


def test_an_ex_date_filed_under_a_new_name_reaches_the_held_one(data: Path) -> None:
    path = data / "reference" / "security_master" / "symbol_history.parquet"
    history = pl.read_parquet(path)
    renamed = history.head(1).with_columns(pl.lit("AAANEW").alias("symbol"))
    pl.concat([history, renamed]).write_parquet(path)
    actions(data, [("AAANEW", "Dividend - Rs 2 Per Share", TRADE)])
    assert context(data).ex_dates == {"AAA", "AAANEW"}


# -- one rule for whether a ratio is believable -----------------------------------------------

BEFORE = DAYS[-2]  # an ex-date on which the held name does not trade


def test_a_no_action_row_on_another_day_does_not_waive_a_contradicted_ratio(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prices(data, DAYS, drop=(("AAA", BEFORE),))
    actions(data, [("AAA", SPLIT, BEFORE)])
    recorded(data, monkeypatch, ("AAA", LAST, "NO ACTION"))
    with pytest.raises(InputsUnavailable, match=f"AAA.*contradicts.*AAA on {BEFORE}"):
        live(data).session(LAST, HELD)
    recorded(data, monkeypatch, ("AAA", BEFORE, "NO ACTION"))  # the day the message names
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1


@pytest.mark.parametrize("moved", [0.215, 0.186, 1.7])
def test_any_big_move_with_no_action_stops_a_held_name(
    data: Path, monkeypatch: pytest.MonkeyPatch, moved: float
) -> None:
    prices(data, DAYS, AAA=(LAST, moved))
    with pytest.raises(InputsUnavailable, match=r"AAA.*no action"):
        live(data).session(LAST, HELD)
    recorded(data, monkeypatch, ("AAA", LAST, "NO ACTION"))
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 1


def test_a_recorded_row_replaces_nse_and_is_judged_like_any_ratio(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prices(data, DAYS, drop=(("AAA", BEFORE),), AAA=(BEFORE, 0.25))  # 25% off the ratio
    actions(data, [("AAA", "Face Value Split", BEFORE)])
    recorded(data, monkeypatch, ("AAA", BEFORE, SPLIT))
    assert live(data).session(LAST, HELD).bars["AAA"].ratio == 5
