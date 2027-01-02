"""P1-05: one look at the holdout per candidate, and no other way in.

Synthetic prices, a temporary ledger and a temporary `validation.yaml` only. Nothing here may ever
touch the real data or the real ledger.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import polars as pl
import pytest

from pipelines.state import State
from qp import coverage as cov
from qp.data import (
    announcements,
    broker_jobs,
    corporate_actions,
    liquidity_universe,
    nse_mcp,
    smartapi,
    store,
)
from qp.data import universe_membership as um
from qp.data.bhavcopy import SCHEMA
from qp.data.calendar import IST
from qp.features.store import FeatureView
from qp.monitor import status
from qp.strategies import base
from qp.validation import backtest as bt
from qp.validation import guard, holdout, ledger, trials

pytestmark = pytest.mark.leakage

NAME = "index_trend_filter"
START = date(2008, 3, 3)  # the temporary config's holdout.start
ROOT = Path(__file__).parents[1]


def _days(count: int) -> list[date]:
    days: list[date] = []
    day = date(2006, 1, 2)
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


SPLIT = date(2008, 6, 2)  # a 10:1 split of NIFTYBEES, after START


def _csv(
    data_dir: Path,
    ex: date,
    symbol: str = "OTHER",
    purpose: str = "Annual General Meeting/Dividend - Rs 1 Per Share",
) -> None:
    """One filed NSE corporate-action CSV."""
    folder = data_dir.joinpath(*corporate_actions.RAW_FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{symbol}-{ex:%Y%m%d}.csv").write_text(
        f"SYMBOL,SERIES,PURPOSE,FACE VALUE,EX-DATE\n{symbol},EQ,{purpose},10,{ex:%d-%b-%Y}\n",
        encoding="utf-8",
    )


def _recorded(monkeypatch: pytest.MonkeyPatch, *rows: tuple[str, str, date]) -> None:
    """The hand-recorded actions file, as (symbol, purpose, ex_date)."""
    frame = pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "company": [""] * len(rows),
            "series": ["EQ"] * len(rows),
            "purpose": [r[1] for r in rows],
            "face_value": [None] * len(rows),
            "ex_date": [r[2] for r in rows],
            "source": [corporate_actions.RECORDED_FILE.name] * len(rows),
        },
        schema_overrides={
            "symbol": pl.String,
            "company": pl.String,
            "series": pl.String,
            "purpose": pl.String,
            "face_value": pl.Float64,
            "ex_date": pl.Date,
            "source": pl.String,
        },
    )
    monkeypatch.setattr(corporate_actions, "read_recorded", lambda: frame)


def _split_prices(data_dir: Path, symbol: str, day: date) -> None:
    """Divide `symbol`'s prices by ten from `day`, as a split shows in the store."""
    frame = store.read_year(data_dir, day.year)
    after = (pl.col("symbol") == symbol) & (pl.col("date") >= day)
    store.write_year(
        data_dir,
        day.year,
        frame.with_columns(
            pl.when(after).then(pl.col(c) / 10).otherwise(pl.col(c)).alias(c)
            for c in ("open", "high", "low", "close")
        ),
    )


def _store(data_dir: Path, count: int = 700) -> None:
    days = _days(count)
    rise = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0.001, 0.006, count)))
    frames = []
    for symbol, close in (("NIFTYBEES", rise), ("LIQUIDBEES", np.full(count, 1000.0))):
        columns = {n: pl.Series(n, [None] * count, dtype=t) for n, t in SCHEMA.items()}
        frames.append(
            pl.DataFrame(columns).with_columns(
                pl.Series("date", days, dtype=pl.Date),
                pl.lit(symbol).alias("symbol"),
                pl.lit("EQ").alias("series"),
                pl.Series("open", close),
                pl.Series("high", close * 1.01),
                pl.Series("low", close * 0.99),
                pl.Series("close", close),
                pl.lit(1000).cast(SCHEMA["volume"]).alias("volume"),
                pl.lit(1e8).alias("turnover"),
            )
        )
    prices = pl.concat(frames)
    for year in sorted({d.year for d in days}):
        store.write_year(data_dir, year, prices.filter(pl.col("date").dt.year() == year))
    master = data_dir / "reference" / "security_master"
    master.mkdir(parents=True)
    pl.DataFrame(
        schema={
            "security_id": pl.String,
            "symbol": pl.String,
            "series": pl.String,
            "isin": pl.String,
            "valid_from": pl.Date,
            "valid_to": pl.Date,
            "source": pl.String,
            "as_of": pl.Date,
        }
    ).write_parquet(master / "symbol_history.parquet")
    tri = data_dir / "raw" / "index_history" / "NIFTY_50" / "TR"
    tri.mkdir(parents=True)
    lines = ["Date,Total Returns Index"]
    lines += [f"{d:%d %b %Y},{1000 + i}" for i, d in enumerate(days)]
    (tri / f"tri_{days[0]:%d%m%Y}to{days[-1]:%d%m%Y}.csv").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def _passed_row(version: str, **over: str) -> dict[str, object]:
    row: dict[str, object] = dict.fromkeys(ledger.COLUMNS, "")
    row.update(
        run_id="gate-run",
        strategy=NAME,
        strategy_version=version,
        params_json=json.dumps({"capital": "default"}),
        passed="true",
        status="completed",
        coverage="full",
        trials=0,
        trial_sharpes_json="[]",
    )
    row.update(over)
    return row


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    config = tmp_path / "config"
    config.mkdir()
    (config / "validation.yaml").write_text(f"holdout:\n  start: {START}\n", encoding="utf-8")
    monkeypatch.setenv("QP_CONFIG_DIR", str(config))
    data_dir = tmp_path / "data"
    _store(data_dir)
    book = tmp_path / "trial_ledger.csv"
    ledger.create(book)
    ledger.append(book, _passed_row(trials.code_version()))
    monkeypatch.setattr(holdout, "_ledger_file", lambda: book)
    monkeypatch.setattr(liquidity_universe, "store_coverage", lambda _d: cov.Coverage.FULL)
    _csv(data_dir, _days(700)[-1])
    _recorded(monkeypatch)
    marker = data_dir / "holdout_looks" / f"{NAME}.json"
    return SimpleNamespace(data=data_dir, book=book, marker=marker, config=config, tmp=tmp_path)


def _open(s: SimpleNamespace, name: str = NAME) -> holdout.HoldoutResult:
    return holdout.open_once(name, s.data)


def _spent(s: SimpleNamespace) -> bool:
    return s.marker.exists() or any(r["status"].startswith("holdout") for r in ledger.read(s.book))


def _on_holdout_read(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Run `action` each time the price store is scanned with the holdout open."""
    real = holdout.scan_prices

    def spy(data_dir: Path) -> pl.LazyFrame:
        if guard.opened():
            action()
        return real(data_dir)

    monkeypatch.setattr(holdout, "scan_prices", spy)


# --- the one look -------------------------------------------------------------------------------


def test_the_look_runs_the_strategy_on_the_holdout_and_records_it(setup: SimpleNamespace) -> None:
    result = _open(setup)
    assert result.first >= START
    assert result.last == _days(700)[-1]
    assert {"sharpe", "max_drawdown", "cagr"} <= set(result.metrics)
    assert result.benchmark is not None
    rows = ledger.read(setup.book)[1:]
    assert [r["status"] for r in rows] == ["holdout", "holdout_completed"]
    assert ledger.trials_in(rows) == 2
    assert "at capital 1000000" in rows[-1]["notes"]
    assert {r["strategy_version"] for r in rows} == {trials.code_version()}
    assert setup.marker.is_file()
    assert not guard.opened()
    assert holdout.research_prices(setup.data).collect()["date"].max() < START
    assert not (setup.data / "features").exists()  # computed in memory, nothing left behind


def test_the_look_runs_at_the_paper_capital(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bt.backtest
    capitals: list[Decimal] = []

    def spy(name: str, data: bt.MarketData, **kwargs: Any) -> bt.BacktestRun:
        run = real(name, data, **kwargs)
        capitals.append(run.capital)
        return run

    monkeypatch.setattr(bt, "backtest", spy)
    _open(setup)
    assert capitals == [Decimal(1_000_000)] * 2  # the rehearsal and the look


def test_the_look_is_recorded_before_any_holdout_row_is_read(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[bool, list[str]]] = []
    _on_holdout_read(
        monkeypatch,
        lambda: seen.append(
            (setup.marker.exists(), [r["status"] for r in ledger.read(setup.book)])
        ),
    )
    _open(setup)
    assert seen
    assert all(marked and "holdout" in statuses for marked, statuses in seen)


def test_a_second_call_fails_and_reads_nothing(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(setup)
    before = setup.book.read_bytes()
    reads: list[int] = []
    monkeypatch.setattr(holdout, "scan_prices", lambda _d: reads.append(1))
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)
    assert not reads
    assert setup.book.read_bytes() == before


@pytest.mark.parametrize("crash", [KeyboardInterrupt, RuntimeError])
def test_a_crash_partway_still_spends_the_look(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, crash: type[BaseException]
) -> None:
    def fail() -> None:
        raise crash("boom")

    _on_holdout_read(monkeypatch, fail)
    with pytest.raises(crash):
        _open(setup)
    assert ledger.read(setup.book)[-1]["status"] == "holdout_crashed"
    assert not guard.opened()
    monkeypatch.undo()
    monkeypatch.setenv("QP_CONFIG_DIR", str(setup.config))
    monkeypatch.setattr(holdout, "_ledger_file", lambda: setup.book)
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)


def test_the_marker_alone_refuses_as_after_a_hard_kill(setup: SimpleNamespace) -> None:
    setup.marker.parent.mkdir()
    setup.marker.write_text("", encoding="utf-8")  # killed while writing it
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)


def test_the_ledger_row_alone_refuses_from_another_data_folder(setup: SimpleNamespace) -> None:
    _open(setup)
    setup.marker.unlink()
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)


def test_two_concurrent_callers_get_one_look(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Barrier(2, timeout=60)
    real = holdout._claim

    def claim(*args: Any) -> Path:
        gate.wait()  # both have passed every check
        return real(*args)

    monkeypatch.setattr(holdout, "_claim", claim)
    # MLflow's first import is not thread-safe, and the two rehearsals share its store
    trials.TrialLog(setup.book, setup.data / "mlruns").start("x", {}, "full", trials=0)
    outcomes: list[object] = []

    def call() -> None:
        try:
            outcomes.append(_open(setup))
        except BaseException as error:
            outcomes.append(error)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert sorted(type(o).__name__ for o in outcomes) == ["HoldoutError", "HoldoutResult"]
    statuses = [r["status"] for r in ledger.read(setup.book)]
    assert statuses.count("holdout") == 1


def test_the_ledger_check_holds_when_the_data_folders_differ(setup: SimpleNamespace) -> None:
    """The row is checked again under the ledger's lock, so a second marker does not help."""
    params = base.load_strategy_config(NAME).params
    row = _passed_row("v", status="holdout", params_json=json.dumps(dict(params)), passed="")
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        ledger.append(
            setup.book,
            row,
            lambda _rows: holdout._refuse_if_seen(NAME, dict(params), [_as_text(row)], "x"),
        )
    assert len(ledger.read(setup.book)) == 1


def _as_text(row: dict[str, object]) -> dict[str, str]:
    return {key: str(value) for key, value in row.items()}


def test_new_code_or_parameters_do_not_buy_a_new_look(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(setup)
    monkeypatch.setattr(trials, "code_version", lambda: "0123456789ab")
    ledger.append(setup.book, _passed_row("0123456789ab"))
    real = base.load_strategy_config
    changed = real(NAME)
    monkeypatch.setattr(
        base,
        "load_strategy_config",
        lambda _n: SimpleNamespace(params={**changed.params, "ma_days": 150}),
    )
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)


def test_the_same_parameters_under_a_new_name_are_refused(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(setup)
    monkeypatch.setitem(bt.STRATEGIES, "trend_again", bt.STRATEGIES[NAME])
    same = base.load_strategy_config(NAME)
    monkeypatch.setattr(base, "load_strategy_config", lambda _n: same)
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup, "trend_again")


# --- refusals that must not spend the look ------------------------------------------------------


def _no_gate_pass(s: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(trials, "code_version", lambda: "edited-since")
    return "no passing"


def _survivors(s: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(liquidity_universe, "store_coverage", lambda _d: cov.Coverage.SURVIVOR_ONLY)
    return "survivor_only"


def _no_holdout_prices(s: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    (s.config / "validation.yaml").write_text("holdout:\n  start: 2030-01-01\n", encoding="utf-8")
    return "nothing to open"


def _no_tri(s: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    for file in s.data.glob("raw/index_history/NIFTY_50/TR/*.csv"):
        file.unlink()
    return "TRI"


def _broken_run(s: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    (s.data / "reference" / "security_master" / "symbol_history.parquet").unlink()
    return "symbol_history"


@pytest.mark.parametrize(
    "break_it", [_no_gate_pass, _survivors, _no_holdout_prices, _no_tri, _broken_run]
)
def test_a_refusal_before_the_look_spends_nothing(
    setup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    break_it: Callable[[SimpleNamespace, pytest.MonkeyPatch], str],
) -> None:
    match = break_it(setup, monkeypatch)
    with pytest.raises((holdout.HoldoutError, cov.SurvivorOnlyError, OSError), match=match):
        _open(setup)
    assert not _spent(setup)


def test_a_ledger_that_cannot_be_written_spends_nothing(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise ledger.LedgerError("disk full")

    monkeypatch.setattr(ledger, "append", refuse)
    reads: list[int] = []
    _on_holdout_read(monkeypatch, lambda: reads.append(1))
    with pytest.raises(ledger.LedgerError, match="disk full"):
        _open(setup)
    assert not setup.marker.exists()
    assert not reads


def test_an_unknown_strategy_is_refused(setup: SimpleNamespace) -> None:
    with pytest.raises(holdout.HoldoutError, match="unknown strategy"):
        _open(setup, "nothing")


# --- no other way in ----------------------------------------------------------------------------


def _notebook(source: str, **names: object) -> None:
    """Run `source` as a notebook cell would: its code belongs to no file of the repo."""
    exec(compile(source, "<ipython-input-1>", "exec"), {"__name__": "__main__", **names})  # noqa: S102


def _unreadable(data_dir: Path, folder: str, name: str = "prices.parquet") -> None:
    """A holdout-year file that is not Parquet: reading it at all would fail differently."""
    target = data_dir / folder
    target.mkdir(parents=True)
    (target / name).write_bytes(b"not parquet")


@pytest.mark.parametrize(
    "call",
    [
        "store.read_prices(d)",
        "store.scan_prices(d)",
        "store.read_year(d, 2026)",
        "smartapi.read_broker_prices(d)",
        "smartapi.cross_check(d)",
        "um.universe('NIFTY_50', date(2026, 1, 5), data_dir=d, allow_holdout=True)",
    ],
)
def test_a_notebook_cannot_load_the_holdout(tmp_path: Path, call: str) -> None:
    _unreadable(tmp_path, "prices_daily/year=2026")
    _unreadable(tmp_path, "prices_broker/year=2026")
    with pytest.raises(holdout.HoldoutError, match="holdout"):
        _notebook(call, store=store, smartapi=smartapi, um=um, date=date, d=tmp_path)


def test_setting_the_flag_without_open_once_opens_nothing(tmp_path: Path) -> None:
    _unreadable(tmp_path, "prices_daily/year=2026")
    token = guard._LOOK.set(True)
    try:
        assert not guard.opened()
        assert guard.research_end() == date(2025, 1, 1)
        with pytest.raises(holdout.HoldoutError):
            _notebook("store.read_prices(d)", store=store, d=tmp_path)
    finally:
        guard._LOOK.reset(token)


def test_ingestion_and_the_daily_run_still_load_recent_days(tmp_path: Path) -> None:
    _store(tmp_path, count=5)
    store.write_year(tmp_path, 2026, pl.DataFrame(schema=SCHEMA))
    for name in ("src/qp/cli.py", "pipelines/steps.py", "src/qp/data/update.py"):
        code = compile("store.read_prices(d)", str(ROOT / name), "exec")
        exec(code, {"store": store, "d": tmp_path})  # noqa: S102


def test_a_store_without_holdout_years_is_open_to_anyone(tmp_path: Path) -> None:
    _store(tmp_path, count=5)
    _notebook("assert store.read_prices(d).height == 10", store=store, d=tmp_path)


def test_stored_holdout_features_are_refused(tmp_path: Path) -> None:
    (tmp_path / "features").mkdir()
    (tmp_path / "features" / "features_2026.parquet").write_bytes(b"not parquet")
    with pytest.raises(holdout.HoldoutError, match="holdout"):
        FeatureView.open(tmp_path)


def test_a_notebook_cannot_read_news_as_of_a_holdout_moment(tmp_path: Path) -> None:
    moment = datetime(2026, 12, 1, 9, 0, tzinfo=IST)
    with announcements.NewsStore(tmp_path / "state.duckdb") as news:
        for call in (
            "news.features_as_of(moment, 'v1')",
            "news.research_as_of(moment, 'v1')",
            "news.unread(['ABC'], moment.date(), 'v1', 5)",
        ):
            with pytest.raises(holdout.HoldoutError):
                _notebook(call, news=news, moment=moment)


# --- corporate actions and the benchmark must cover the holdout ---------------------------------


@pytest.mark.parametrize("source", ["recorded", "nse"])
def test_a_split_inside_the_holdout_is_applied(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    plain = _numbers_of(setup)
    _split_prices(setup.data, "NIFTYBEES", SPLIT)
    purpose = "Face Value Split From Rs 10 To Re 1"
    if source == "recorded":
        _recorded(monkeypatch, ("NIFTYBEES", purpose, SPLIT))
    else:
        _csv(setup.data, SPLIT, "NIFTYBEES", purpose)
    result = _open(setup)
    assert result.metrics["max_drawdown"] < 0.5
    assert result.metrics["total_return"] == pytest.approx(plain["total_return"], abs=0.02)


def _numbers_of(setup: SimpleNamespace) -> dict[str, float]:
    """The holdout numbers of the same store without a split, from a look then undone."""
    before = setup.book.read_bytes()
    metrics = dict(_open(setup).metrics)
    setup.book.write_bytes(before)
    setup.marker.unlink()
    return metrics


def test_an_unrecorded_split_gives_no_result(setup: SimpleNamespace) -> None:
    _split_prices(setup.data, "NIFTYBEES", SPLIT)
    with pytest.raises(holdout.HoldoutError, match="split"):
        _open(setup)
    assert ledger.read(setup.book)[-1]["status"] == "holdout_crashed"


def test_a_recorded_holdout_action_the_prices_do_not_show_gives_no_result(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _recorded(monkeypatch, ("NIFTYBEES", "Face Value Split From Rs 10 To Re 1", SPLIT))
    with pytest.raises(holdout.HoldoutError, match="recorded"):
        _open(setup)
    assert ledger.read(setup.book)[-1]["status"] == "holdout_crashed"


def test_action_files_that_stop_short_are_refused_unspent(setup: SimpleNamespace) -> None:
    for file in setup.data.joinpath(*corporate_actions.RAW_FOLDER).glob("*.csv"):
        file.unlink()
    _csv(setup.data, START)
    with pytest.raises(holdout.HoldoutError, match="corporate-action"):
        _open(setup)
    assert not _spent(setup)


def test_a_tri_that_stops_short_of_the_prices_is_refused_unspent(setup: SimpleNamespace) -> None:
    days = _days(700)
    for file in setup.data.glob("raw/index_history/NIFTY_50/TR/*.csv"):
        file.rename(file.with_name(f"tri_{days[0]:%d%m%Y}to{days[-20]:%d%m%Y}.csv"))
    with pytest.raises(holdout.HoldoutError, match="TRI"):
        _open(setup)
    assert not _spent(setup)


def test_a_row_written_after_the_first_check_is_caught_under_the_ledger_lock(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another checkout with another data folder: only the check inside `ledger.append` sees it."""
    real = holdout._claim

    def claim(*args: Any) -> Path:
        ledger.append(setup.book, _passed_row("v", status="holdout", params_json="{}", passed=""))
        return real(*args)

    monkeypatch.setattr(holdout, "_claim", claim)
    reads: list[int] = []
    _on_holdout_read(monkeypatch, lambda: reads.append(1))
    with pytest.raises(holdout.HoldoutError, match="already opened"):
        _open(setup)
    assert not reads
    assert not setup.marker.exists()


# --- loaders the review named -------------------------------------------------------------------


def test_a_callers_config_cannot_move_the_universe_cap_outside_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = tmp_path / "later.yaml"
    later.write_text("holdout:\n  start: 2030-01-01\n", encoding="utf-8")
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    with pytest.raises(um.UniverseError, match="locked holdout"):
        um.universe("NIFTY_50", date(2026, 1, 5), data_dir=tmp_path, validation_config=later)


@pytest.mark.parametrize(
    "call",
    [
        "um.load_membership(d)",
        "nse_mcp.close_verification(d, date(2026, 1, 5))",
        "broker_jobs.daily_symbols(d, ['NIFTYBEES'], on_or_before=date(2026, 1, 5))",
    ],
)
def test_a_notebook_cannot_read_recent_rows_through_the_helpers(tmp_path: Path, call: str) -> None:
    _unreadable(tmp_path, "prices_daily/year=2026")
    with pytest.raises(holdout.HoldoutError, match="holdout"):
        _notebook(call, um=um, nse_mcp=nse_mcp, broker_jobs=broker_jobs, date=date, d=tmp_path)


# -- P1-10: `qp.monitor.status` is operational, and hands research no holdout data -----------


@pytest.mark.parametrize(
    "call",
    [
        "status.daily_symbols(d, ['NIFTYBEES'], on_or_before=date(2026, 1, 5))",
        "status.nse_mcp.close_verification(d, date(2026, 1, 5))",
    ],
)
def test_a_notebook_cannot_reach_the_loaders_through_qp_monitor(tmp_path: Path, call: str) -> None:
    _unreadable(tmp_path, "prices_daily/year=2026")
    with pytest.raises(holdout.HoldoutError, match="holdout"):
        _notebook(call, status=status, date=date, d=tmp_path)


def test_what_status_hands_a_notebook_holds_no_holdout_figure(tmp_path: Path) -> None:
    day = date(2026, 1, 5)
    values: dict[str, object] = {name: None for name in SCHEMA}
    values |= {"date": day, "symbol": "ABC", "series": "EQ", "source": "tejhq"}
    values |= {"close": 4321.75, "volume": 987654, "turnover": 8765432.25}
    store.write_year(tmp_path, 2026, pl.DataFrame([values], schema=SCHEMA))
    # the text `nse_check` leaves in the run record when a close differs
    said = "stored closes differ from NSE (stored, NSE): {'ABC': (4321.75, 4400)}; was 4321.75"
    with State(tmp_path / "state.duckdb") as state:
        state.start_run("r1", datetime(2026, 1, 5, 20, tzinfo=UTC))
        state.record_step("r1", day, "nse_check", "failed", said)
        state.finish_run("r1", datetime(2026, 1, 5, 21, tzinfo=UTC), "failed", said)
    got: dict[str, object] = {}
    _notebook(
        "got['out'] = status.collect(d, now=now, etfs=['ABC'], max_pending=5)",
        status=status,
        got=got,
        d=tmp_path,
        now=datetime(2026, 1, 5, 20, tzinfo=UTC),
    )
    out = got["out"]
    assert isinstance(out, status.Snapshot)
    text = "\n".join([*status.status_lines(out), *out.steps, *out.problems])
    assert "0 of 1 closes verified" in text  # it did read that session
    assert "nse_check: failed" in text  # it did read the run record
    assert "differ from NSE" not in text  # whose words are never repeated
    for figure in ("4321", "4400", "987654", "8765432"):
        assert figure not in text
