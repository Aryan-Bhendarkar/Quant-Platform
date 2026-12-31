"""The pipeline asks `close_verification` and hands the answer to the OMS (ADR 0024)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from exec_helpers import CASH, COSTS, Book, D, market

from pipelines.paper import close_check, unchecked_sessions
from qp.data.calendar import IST
from qp.data.smartapi import BROKER_SCHEMA
from qp.execution.paper import PaperAdapter
from qp.execution.types import Intent
from qp.risk.gate import Instrument, Quote
from qp.validation.holdout import HoldoutError, holdout_start
from test_nse_lag import broker_rows, put_report, stored
from test_nse_mcp import SESSION

ROOT = Path(__file__).resolve().parents[2]


def ask(data: Path, symbol: str, tmp_path: Path) -> tuple[str, ...]:
    """The reasons an order for `symbol` gets, decided on `SESSION`'s stored closes."""
    check = close_check(data, SESSION, [symbol])
    book = Book(tmp_path / "book", adapter=lambda f: PaperAdapter(f / "b.json", CASH, COSTS))
    trade = SESSION + timedelta(days=1)
    book.clock.now = datetime(SESSION.year, SESSION.month, SESSION.day, 19, 30, tzinfo=IST)
    context = market(
        SESSION,
        trade,
        quotes={symbol: Quote(Decimal(100), SESSION)},
        instruments={symbol: Instrument("share", "s")},
        check=check,
    )
    (result,) = book.oms.submit([Intent(symbol, "buy", 1)], context)
    assert result.status == "refused"
    assert book.adapter.lookup(result.client_id) is None
    return result.reasons


@pytest.mark.leakage
def test_a_broker_only_close_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    stored(data, ["AAA"])
    broker_rows(data, ["BRK"], close=float(D(100)))
    reasons = ask(data, "BRK", tmp_path)
    assert any("not confirmed against NSE" in r for r in reasons)


@pytest.mark.leakage
def test_a_suspect_session_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    stored(data, ["AAA"])
    put_report(data, SESSION.isoformat(), status="suspect", mismatches={"AAA": [99.0, 102.4]})
    assert any("suspect" in r for r in ask(data, "AAA", tmp_path))


@pytest.mark.leakage
def test_a_missing_close_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    stored(data, ["AAA"])
    assert any("no stored EQ close" in r for r in ask(data, "GONE", tmp_path))


def test_an_official_close_passes_the_check(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA"])
    check = close_check(tmp_path, SESSION, ["AAA"])
    assert check.reason("AAA") is None
    assert check.reason("NOT_ASKED") == "not asked"


def _run_as(name: str, code: str, **names: object) -> dict[str, object]:
    """Run `code` as if it lived in the file `name`: the holdout guard judges callers by file."""
    scope: dict[str, object] = dict(names)
    exec(compile(code, str(ROOT / name), "exec"), scope)  # noqa: S102
    return scope


def _recent(tmp_path: Path) -> None:
    assert holdout_start() <= SESSION
    stored(tmp_path, ["AAA"])


@pytest.mark.leakage
def test_the_daily_run_can_check_closes_after_the_holdout_start(tmp_path: Path) -> None:
    _recent(tmp_path)
    scope = _run_as(
        "pipelines/steps.py", "found = ask(d, s, ['AAA'])", ask=close_check, d=tmp_path, s=SESSION
    )
    assert scope["found"].reason("AAA") is None  # type: ignore[attr-defined]


@pytest.mark.leakage
@pytest.mark.parametrize("name", ["research/notebook.py", "src/qp/features/x.py"])
def test_research_cannot_reach_recent_closes_through_the_paper_path(
    tmp_path: Path, name: str
) -> None:
    _recent(tmp_path)
    with pytest.raises(HoldoutError, match="close_check"):
        _run_as(name, "ask(d, s, ['AAA'])", ask=close_check, d=tmp_path, s=SESSION)


# -- how long the held closes have been unchecked (owner decision 2026-12-31) -------------------

DAYS = [SESSION - timedelta(days=n) for n in range(5, -1, -1)]


def broker_days(data: Path, days: list[date], symbols: list[str]) -> None:
    columns = {name: pl.Series(name, [], t) for name, t in BROKER_SCHEMA.items()}
    rows = [(d, s) for d in days for s in symbols]
    frame = (
        pl.DataFrame(columns)
        .clear(len(rows))
        .with_columns(
            pl.Series("date", [d for d, _ in rows], pl.Date),
            pl.Series("symbol", [s for _, s in rows], pl.String),
            pl.lit("EQ").alias("series"),
            pl.lit(102.4).alias("close"),
            pl.lit(1500, pl.Int64).alias("volume"),
        )
    )
    target = data / "prices_broker" / f"year={SESSION.year}" / "prices.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(target)


def test_unchecked_sessions_counts_back_to_the_last_checked_one(tmp_path: Path) -> None:
    broker_days(tmp_path, DAYS, ["AAA"])
    assert unchecked_sessions(tmp_path, DAYS, ["AAA"]) == 6
    day = DAYS[3]  # confirmed by the nightly check
    put_report(tmp_path, day.isoformat(), status="ok", confirmed={"AAA": 102.4})
    assert unchecked_sessions(tmp_path, DAYS, ["AAA"]) == 2


def test_a_late_check_of_the_last_session_ends_the_count(tmp_path: Path) -> None:
    broker_days(tmp_path, DAYS, ["AAA"])
    put_report(tmp_path, SESSION.isoformat(), status="ok", confirmed={"AAA": 102.4})
    assert unchecked_sessions(tmp_path, DAYS, ["AAA"]) == 0


def test_a_name_that_did_not_trade_is_not_an_unchecked_price(tmp_path: Path) -> None:
    """A suspended stock is fix 11's business, not this count."""
    stored(tmp_path, ["AAA"])
    assert unchecked_sessions(tmp_path, DAYS, ["AAA", "GONE"]) == 0


def test_a_session_with_no_prices_at_all_is_unchecked(tmp_path: Path) -> None:
    stored(tmp_path, ["AAA"])
    days = [*DAYS[1:], SESSION + timedelta(days=1)]
    assert unchecked_sessions(tmp_path, days, ["AAA"]) == 1
    assert unchecked_sessions(tmp_path, days, []) == 0


@pytest.mark.parametrize("sessions", [[], DAYS[-4:], DAYS[::-1], [*DAYS, DAYS[-1]]])
def test_too_few_or_unordered_sessions_are_unknown(tmp_path: Path, sessions: list[date]) -> None:
    stored(tmp_path, ["AAA"])
    assert unchecked_sessions(tmp_path, sessions, ["AAA"]) is None


def test_a_missing_broker_row_is_not_proof_a_name_did_not_trade(tmp_path: Path) -> None:
    broker_days(tmp_path, DAYS[:-1], ["AAA"])
    other = tmp_path / "other"
    broker_days(other, [SESSION], ["BBB"])
    rows = pl.concat(
        [
            pl.read_parquet(p, hive_partitioning=False)
            for p in (
                tmp_path / "prices_broker" / f"year={SESSION.year}" / "prices.parquet",
                other / "prices_broker" / f"year={SESSION.year}" / "prices.parquet",
            )
        ]
    )
    rows.write_parquet(tmp_path / "prices_broker" / f"year={SESSION.year}" / "prices.parquet")
    assert unchecked_sessions(tmp_path, DAYS, ["AAA"]) == 6
