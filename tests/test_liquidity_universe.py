"""The liquidity universe (P0-15) and the survivor-only stamp.

Every symbol and number below is made up. Leakage tests plant rows after `asof` and check the
answer cannot move.
"""

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from qp import cli
from qp.coverage import Coverage, SurvivorOnlyError, require_full
from qp.data import liquidity_universe as lq
from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year

ASOF = date(2020, 6, 30)
PRICE_COLS = set(lq.PRICE_COLUMNS)

HISTORY_SCHEMA = {
    "security_id": pl.String,
    "symbol": pl.String,
    "series": pl.String,
    "isin": pl.String,
    "valid_from": pl.Date,
    "valid_to": pl.Date,
    "source": pl.String,
    "as_of": pl.Date,
}


def sessions(first: date, last: date) -> list[date]:
    days = (last - first).days + 1
    return [d for d in (first + timedelta(days=i) for i in range(days)) if d.weekday() < 5]


def rows(
    symbol: str,
    value: float,
    first: date = date(2019, 12, 1),
    last: date = ASOF,
    *,
    series: str = "EQ",
    isin: str | None = None,
) -> list[dict[str, object]]:
    return [
        {
            "date": d,
            "symbol": symbol,
            "series": series,
            "isin": isin,
            "close": 100.0,
            "volume": int(value / 100),
            "turnover": value,
        }
        for d in sessions(first, last)
    ]


def frame(*groups: list[dict[str, object]]) -> pl.DataFrame:
    schema = {
        "date": pl.Date,
        "symbol": pl.String,
        "series": pl.String,
        "isin": pl.String,
        "close": pl.Float64,
        "volume": pl.Int64,
        "turnover": pl.Float64,
    }
    return pl.DataFrame([r for g in groups for r in g], schema=schema)


def history(*spells: tuple[str, str, date, date | None, str | None]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "security_id": sid,
                "symbol": sym,
                "series": "EQ",
                "isin": isin,
                "valid_from": start,
                "valid_to": end,
                "source": "prices",
                "as_of": start,
            }
            for sid, sym, start, end, isin in spells
        ],
        schema=HISTORY_SCHEMA,
    )


EMPTY = history()


def symbols(result: lq.LiquidUniverse) -> list[str]:
    return result.frame["symbol"].to_list()


# --- ranking ------------------------------------------------------------------------------------


def test_ranks_by_median_traded_value_and_takes_top_n() -> None:
    prices = frame(rows("AAA", 5e6), rows("BBB", 9e6), rows("CCC", 7e6))
    result = lq.liquid_from_prices(prices, EMPTY, ASOF, n=2)
    assert symbols(result) == ["BBB", "CCC"]
    assert result.frame["rank"].to_list() == [1, 2]


def test_median_ignores_a_one_day_spike() -> None:
    spike = rows("SPIKE", 1e6)
    spike[10]["turnover"] = 1e12
    prices = frame(spike, rows("STEADY", 2e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=1)) == ["STEADY"]


def test_ties_break_by_symbol() -> None:
    prices = frame(rows("ZZZ", 3e6), rows("AAA", 3e6), rows("MMM", 3e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=3)) == ["AAA", "MMM", "ZZZ"]


def test_window_is_six_calendar_months_ending_at_asof() -> None:
    assert lq.window_start(date(2020, 6, 30)) == date(2019, 12, 30)
    assert lq.window_start(date(2020, 8, 31)) == date(2020, 2, 29)  # clamps to a real day
    # a day-before-window spike must not count; a spike inside the window must
    old = rows("OLD", 1e6, first=date(2019, 11, 1), last=ASOF)
    for r in old:
        if r["date"] <= date(2019, 12, 30):  # type: ignore[operator]
            r["turnover"] = 1e11
    prices = frame(old, rows("NEW", 2e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=1)) == ["NEW"]


def test_only_eq_series_counts() -> None:
    prices = frame(rows("AAA", 5e6), rows("BEBE", 9e9, series="BE"))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)) == ["AAA"]


def test_minimum_trading_days_is_enforced() -> None:
    few = rows("IPO", 9e9, first=date(2020, 4, 1))  # about 65 sessions
    assert len(few) < lq.MIN_TRADING_DAYS
    prices = frame(few, rows("AAA", 1e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)) == ["AAA"]


def test_security_that_stopped_trading_is_not_listed_at_asof() -> None:
    dead = rows("DEAD", 9e9, last=date(2020, 3, 31))
    prices = frame(dead, rows("AAA", 1e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)) == ["AAA"]


def test_etfs_are_excluded_by_isin() -> None:
    etf = rows("GOLDX", 9e9, isin="INF204KB1234")
    prices = frame(etf, rows("AAA", 1e6, isin="INE000A01012"))
    result = lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)
    assert symbols(result) == ["AAA"]
    assert result.etf_excluded == 1


def test_etf_isin_known_only_from_the_security_master_is_excluded() -> None:
    prices = frame(rows("OLDETF", 9e9), rows("AAA", 1e6))
    hist = history(("S1", "OLDETF", date(2005, 1, 3), None, "INF204KB1234"))
    assert symbols(lq.liquid_from_prices(prices, hist, ASOF, n=5)) == ["AAA"]


# --- security ids and unlinked tickers ----------------------------------------------------------


def test_a_renamed_company_is_one_security() -> None:
    first = rows("OLDNAME", 4e6, first=date(2019, 12, 1), last=date(2020, 3, 31))
    second = rows("NEWNAME", 4e6, first=date(2020, 4, 1), last=ASOF)
    hist = history(
        ("S1", "OLDNAME", date(2005, 1, 3), date(2020, 3, 31), None),
        ("S1", "NEWNAME", date(2020, 4, 1), None, None),
    )
    result = lq.liquid_from_prices(frame(first, second), hist, ASOF, n=5)
    assert result.frame["security_id"].to_list() == ["S1"]
    assert symbols(result) == ["NEWNAME"]  # the ticker it trades under at asof
    inside = [r for r in first + second if r["date"] > lq.window_start(ASOF)]  # type: ignore[operator]
    assert result.frame["trading_days"][0] == len(inside)


def test_unlinked_tickers_are_kept_and_their_share_reported() -> None:
    prices = frame(rows("LINKED", 6e6), rows("LOOSE", 2e6))
    hist = history(("S1", "LINKED", date(2005, 1, 3), None, None))
    result = lq.liquid_from_prices(prices, hist, ASOF, n=5)
    assert symbols(result) == ["LINKED", "LOOSE"]
    assert result.frame["security_id"].to_list() == ["S1", None]
    assert result.unlinked_value_share == pytest.approx(2 / 8)
    assert result.unlinked_in_top == 1


def test_a_ticker_two_securities_claim_is_treated_as_unlinked() -> None:
    prices = frame(rows("CLASH", 6e6))
    hist = history(
        ("S1", "CLASH", date(2005, 1, 3), None, None),
        ("S2", "CLASH", date(2005, 1, 3), None, None),
    )
    result = lq.liquid_from_prices(prices, hist, ASOF, n=5)
    assert result.frame["security_id"].to_list() == [None]
    assert result.unlinked_value_share == pytest.approx(1.0)


def test_traded_value_falls_back_to_close_times_volume() -> None:
    group = rows("NOTURN", 5e6)
    for r in group:
        r["turnover"] = None
    prices = frame(group, rows("AAA", 1e6))
    result = lq.liquid_from_prices(prices, EMPTY, ASOF, n=1)
    assert symbols(result) == ["NOTURN"]  # 100 * int(5e6 / 100) = 5e6


# --- point in time ------------------------------------------------------------------------------


@pytest.mark.leakage
def test_rows_after_asof_do_not_change_the_universe() -> None:
    base = frame(rows("AAA", 5e6), rows("BBB", 9e6), rows("CCC", 7e6))
    before = lq.liquid_from_prices(base, EMPTY, ASOF, n=2)
    future = frame(
        rows("AAA", 5e12, first=ASOF + timedelta(days=1), last=ASOF + timedelta(days=200)),
        rows("NEWCO", 9e13, first=ASOF + timedelta(days=1), last=ASOF + timedelta(days=200)),
    )
    after = lq.liquid_from_prices(pl.concat([base, future]), EMPTY, ASOF, n=2)
    assert after.frame.equals(before.frame)
    assert after.unlinked_value_share == before.unlinked_value_share


@pytest.mark.leakage
def test_a_symbol_spell_that_starts_after_asof_is_invisible() -> None:
    prices = frame(rows("AAA", 5e6))
    late = history(("S1", "AAA", ASOF + timedelta(days=30), None, None))
    assert lq.liquid_from_prices(prices, late, ASOF, n=5).frame["security_id"].to_list() == [None]


@pytest.mark.leakage
def test_a_link_learned_after_asof_is_invisible_even_if_its_valid_from_is_early() -> None:
    """The spell claims to start in 2005 but was only learned after asof: not knowable at asof."""
    prices = frame(rows("AAA", 5e6))
    learned_late = history(("S1", "AAA", date(2005, 1, 3), None, None)).with_columns(
        as_of=pl.lit(ASOF + timedelta(days=30))
    )
    result = lq.liquid_from_prices(prices, learned_late, ASOF, n=5)
    assert result.frame["security_id"].to_list() == [None]


def test_a_stock_with_enough_days_that_stopped_trading_before_asof_is_not_listed() -> None:
    """Enough days for the minimum-days rule, so only the listed-at-asof rule drops it."""
    stopped = rows("STOPPED", 9e9, last=date(2020, 5, 29))
    in_window = [r for r in stopped if r["date"] > lq.window_start(ASOF)]
    assert len(in_window) >= lq.MIN_TRADING_DAYS
    prices = frame(stopped, rows("AAA", 1e6))
    assert symbols(lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)) == ["AAA"]


@pytest.mark.leakage
def test_a_delisting_after_asof_does_not_remove_a_stock() -> None:
    prices = frame(rows("AAA", 5e6))
    hist = history(("S1", "AAA", date(2005, 1, 3), ASOF + timedelta(days=30), None))
    result = lq.liquid_from_prices(prices, hist, ASOF, n=5)
    assert result.frame["security_id"].to_list() == ["S1"]


def test_stored_as_of_is_the_day_after_asof() -> None:
    prices = frame(rows("AAA", 5e6))
    result = lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)
    assert set(result.frame["asof"].to_list()) == {ASOF}
    assert set(result.frame["as_of"].to_list()) == {ASOF + timedelta(days=1)}


# --- the holdout --------------------------------------------------------------------------------


def test_asof_in_the_holdout_is_refused_before_any_data_is_read(tmp_path: Path) -> None:
    locked = lq.holdout_start()
    with pytest.raises(lq.LiquidityError, match="holdout"):
        lq.liquid(n=10, asof=locked, data_dir=tmp_path)
    with pytest.raises(lq.LiquidityError, match="holdout"):
        lq.liquid(n=10, asof=locked + timedelta(days=400), data_dir=tmp_path)


def test_liquid_never_scans_rows_on_or_after_the_holdout(tmp_path: Path) -> None:
    locked = lq.holdout_start()
    day = locked - timedelta(days=1)
    for year, d in ((day.year, day), (locked.year, locked)):
        folder = tmp_path / "prices_daily" / f"year={year}"
        folder.mkdir(parents=True)
        frame(
            [
                {
                    "date": d,
                    "symbol": "AAA",
                    "series": "EQ",
                    "isin": None,
                    "close": 1.0,
                    "volume": 1,
                    "turnover": 1e9,
                }
            ]
        ).with_columns(
            [pl.lit(None, dtype=t).alias(c) for c, t in SCHEMA.items() if c not in PRICE_COLS]
        ).select(list(SCHEMA)).write_parquet(folder / "prices.parquet")
    loaded = lq.load_window(tmp_path, day)
    assert loaded["date"].max() == day


# --- properties ---------------------------------------------------------------------------------


values = st.lists(st.floats(min_value=1e3, max_value=1e10), min_size=2, max_size=8)


@given(values, st.integers(0, 10_000))
@settings(max_examples=30, deadline=None)
def test_result_does_not_depend_on_row_order(vals: list[float], seed: int) -> None:
    prices = frame(*[rows(f"S{i:02d}", v) for i, v in enumerate(vals)])
    shuffled = prices.sample(fraction=1.0, shuffle=True, seed=seed)
    one = lq.liquid_from_prices(prices, EMPTY, ASOF, n=5)
    two = lq.liquid_from_prices(shuffled, EMPTY, ASOF, n=5)
    assert one.frame.equals(two.frame)


@given(values, st.integers(0, 7), st.floats(min_value=1.0, max_value=100.0))
@settings(max_examples=30, deadline=None)
def test_trading_more_never_lowers_a_security_rank(
    vals: list[float], pick: int, factor: float
) -> None:
    pick %= len(vals)
    names = [f"S{i:02d}" for i in range(len(vals))]
    base = frame(*[rows(s, v) for s, v in zip(names, vals, strict=True)])
    boosted_vals = [v * factor if i == pick else v for i, v in enumerate(vals)]
    boosted = frame(*[rows(s, v) for s, v in zip(names, boosted_vals, strict=True)])
    big = len(vals)
    rank_before = lq.liquid_from_prices(base, EMPTY, ASOF, n=big).frame
    rank_after = lq.liquid_from_prices(boosted, EMPTY, ASOF, n=big).frame
    r0 = rank_before.filter(pl.col("symbol") == names[pick])["rank"][0]
    r1 = rank_after.filter(pl.col("symbol") == names[pick])["rank"][0]
    assert r1 <= r0


def test_universe_never_exceeds_n_and_ranks_are_dense() -> None:
    prices = frame(*[rows(f"S{i:02d}", 1e5 + 3.3e6 * ((i * 7) % 30)) for i in range(30)])
    result = lq.liquid_from_prices(prices, EMPTY, ASOF, n=7)
    assert result.frame.height == 7
    assert result.frame["rank"].to_list() == list(range(1, 8))


# --- the monthly table and the cross-check ------------------------------------------------------


def test_month_ends_are_the_last_session_of_each_month() -> None:
    days = sessions(date(2020, 1, 1), date(2020, 4, 15))
    ends = lq.month_ends(days, date(2020, 1, 1), date(2020, 4, 15))
    assert ends == [date(2020, 1, 31), date(2020, 2, 28), date(2020, 3, 31)]  # April is unfinished


def test_overlap_counts_symbols_in_both_lists() -> None:
    assert lq.overlap(["A", "B", "C"], ["B", "C", "D", "E"]) == 2
    assert lq.overlap([], ["A"]) == 0


# --- coverage stamp -----------------------------------------------------------------------------


def test_require_full_accepts_full_only() -> None:
    require_full(Coverage.FULL, "backtest X")
    require_full("full", "backtest X")


@pytest.mark.parametrize("bad", [Coverage.SURVIVOR_ONLY, "survivor_only", "", "FULL?", "partial"])
def test_require_full_refuses_everything_else_with_a_clear_message(bad: str) -> None:
    with pytest.raises(SurvivorOnlyError, match="backtest X"):
        require_full(bad, "backtest X")


def test_survivor_only_message_names_the_remedy() -> None:
    with pytest.raises(SurvivorOnlyError, match="delisted"):
        require_full(Coverage.SURVIVOR_ONLY, "backtest X")


def test_coverage_is_full_only_when_delisted_sentinels_are_in_the_store() -> None:
    last = date(2026, 12, 7)
    held = {s: date(2015, 1, 1) for s in lq.DELISTED_SENTINELS}
    assert lq.assess_coverage(held, last) is Coverage.FULL
    missing = dict(held)
    missing.pop(lq.DELISTED_SENTINELS[0])
    assert lq.assess_coverage(missing, last) is Coverage.SURVIVOR_ONLY
    still_open = {**held, lq.DELISTED_SENTINELS[1]: last}  # "delisted" name still trading: wrong
    assert lq.assess_coverage(still_open, last) is Coverage.SURVIVOR_ONLY


def test_cross_check_reports_overlap_and_marks_missing_and_locked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    span = {"first": date(2019, 6, 1), "last": date(2019, 12, 31)}
    prices = frame(
        rows("AAA", 9e6, **span),
        rows("BBB", 8e6, **span),
        rows("CCC", 7e6, **span),
        rows("DDD", 1e6, **span),
    )

    def fake_universe(index: str, day: date, *, data_dir: Path) -> list[str]:
        if index == "NIFTY_200":
            raise lq.UniverseError("NIFTY_200: no membership data (held: [])")
        return ["AAA", "CCC"]

    monkeypatch.setattr(lq, "universe", fake_universe)
    monkeypatch.setattr(lq, "load_history", lambda _d: EMPTY)
    monkeypatch.setattr(lq, "store_coverage", lambda _d: Coverage.FULL)
    monkeypatch.setattr(lq, "load_window", lambda _d, _a: prices)
    locked = lq.holdout_start().year
    table = lq.cross_check(tmp_path, years=[2019, locked], indices=["NIFTY_100", "NIFTY_200"])
    got = {(r["year"], r["index"]): r for r in table.to_dicts()}
    ok = got[(2019, "NIFTY_100")]
    assert (ok["status"], ok["k"], ok["overlap"], ok["overlap_share"]) == ("ok", 2, 1, 0.5)
    assert got[(2019, "NIFTY_200")]["status"] == "index_not_held"
    assert got[(locked, "NIFTY_100")]["status"] == "holdout_locked"


# --- the stored table ---------------------------------------------------------------------------


def _store(data_dir: Path, prices: pl.DataFrame) -> None:
    """A price store and an empty security master, as `qp data liquid-universe` reads them."""
    full = prices.with_columns(
        [pl.lit(None, dtype=t).alias(c) for c, t in SCHEMA.items() if c not in PRICE_COLS]
    ).select(list(SCHEMA))
    for year in full["date"].dt.year().unique().to_list():
        write_year(data_dir, year, full.filter(pl.col("date").dt.year() == year))
    folder = data_dir / "reference" / "security_master"
    folder.mkdir(parents=True)
    EMPTY.write_parquet(folder / "symbol_history.parquet")


def _build(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> tuple[int, str]:
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    result = CliRunner().invoke(cli.app, ["data", "liquid-universe"])
    return result.exit_code, result.output


@pytest.mark.leakage
def test_the_command_stores_every_month_end_before_the_holdout_and_none_in_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    locked = lq.holdout_start()
    year = locked.year - 1
    before = {"first": date(year, 1, 1), "last": date(year, 12, 31)}
    inside = {"first": locked, "last": locked + timedelta(days=200)}
    _store(
        tmp_path,
        frame(rows("AAA", 5e6, **before), rows("BBB", 9e6, **before), rows("NEW", 9e13, **inside)),
    )
    code, output = _build(monkeypatch, tmp_path)
    assert code == 0, output
    table = pl.read_parquet(tmp_path / "reference" / lq.TABLE_NAME)
    assert table["asof"].max() == sessions(date(year, 1, 1), date(year, 12, 31))[-1]
    assert set(table["symbol"].to_list()) == {"AAA", "BBB"}
    assert table.filter(pl.col("as_of") != pl.col("asof") + timedelta(days=1)).is_empty()
    assert table.filter(pl.col("asof") >= locked).is_empty()

    code, output = _build(monkeypatch, tmp_path)  # a second run changes nothing
    assert code == 0, output
    assert pl.read_parquet(tmp_path / "reference" / lq.TABLE_NAME).equals(table)


def test_the_command_without_a_security_master_names_the_command_that_builds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code, output = _build(monkeypatch, tmp_path)
    assert code == 1
    assert not (tmp_path / "reference" / lq.TABLE_NAME).exists()
    _store(tmp_path, frame(rows("AAA", 5e6, first=date(2019, 1, 1), last=date(2019, 12, 31))))
    (tmp_path / "reference" / "security_master" / "symbol_history.parquet").unlink()
    code, output = _build(monkeypatch, tmp_path)
    assert code == 1
    assert "qp data security-master" in output


def test_an_empty_or_holdout_table_never_replaces_the_stored_one(tmp_path: Path) -> None:
    prices = frame(rows("AAA", 5e6))
    good = lq.liquid_from_prices(prices, EMPTY, ASOF, n=5).frame
    target = lq.write_table(good, tmp_path)
    locked = good.with_columns(pl.lit(lq.holdout_start()).alias("asof"))
    for bad in (good.clear(), pl.DataFrame(), locked):
        with pytest.raises(lq.LiquidityError):
            lq.write_table(bad, tmp_path)
    assert pl.read_parquet(target).equals(good)
