"""`qp validate <strategy>` end to end on a synthetic store (P1-03)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from typer.testing import CliRunner

from qp import cli
from qp.coverage import Coverage
from qp.data import corporate_actions, liquidity_universe
from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year
from qp.features.build import build_features
from qp.validation import ledger


def _store(data_dir: Path) -> None:
    days: list[date] = []
    day = date(2006, 1, 2)
    while len(days) < 700:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    rise = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0.001, 0.006, len(days))))
    frames = []
    for symbol, close in (("NIFTYBEES", rise), ("LIQUIDBEES", np.full(len(days), 1000.0))):
        columns = {n: pl.Series(n, [None] * len(days), dtype=t) for n, t in SCHEMA.items()}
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
        write_year(data_dir, year, prices.filter(pl.col("date").dt.year() == year))
    build_features(data_dir, lambda raw: raw.with_columns(pl.col("close").alias("adj_close")))
    folder = data_dir / "reference"
    (folder / "security_master").mkdir(parents=True)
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
    ).write_parquet(folder / "security_master" / "symbol_history.parquet")


def _invoke(data_dir: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    book = data_dir.parent / "trial_ledger.csv"
    ledger.create(book)
    monkeypatch.setenv(ledger.FILE_ENV, str(book))
    result = CliRunner().invoke(cli.app, ["validate", "index_trend_filter", "--out", str(out)])
    return result.exit_code, result.output


def test_a_survivor_only_store_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _store(tmp_path / "data")
    _no_actions(monkeypatch)
    code, output = _invoke(tmp_path / "data", tmp_path / "out", monkeypatch)
    assert code == 1
    assert "validate index_trend_filter: coverage is survivor_only" in output
    assert not (tmp_path / "out").exists()
    assert ledger.read(tmp_path / "trial_ledger.csv") == []
    assert not (tmp_path / "data" / "mlruns").exists()


def test_a_full_store_writes_a_tear_sheet_and_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(tmp_path / "data")
    _no_actions(monkeypatch)
    monkeypatch.setattr(liquidity_universe, "store_coverage", lambda _d: Coverage.FULL)
    code, output = _invoke(tmp_path / "data", tmp_path / "out", monkeypatch)
    assert code == 1, output
    assert "deflated_sharpe: DSR" in output
    rows = ledger.read(tmp_path / "trial_ledger.csv")
    assert [rows[0]["status"], rows[-1]["status"]] == ["started", "completed"]
    assert (tmp_path / "data" / "mlruns").is_dir()
    assert "FAIL  benchmark" in output and "not held" in output
    assert (tmp_path / "out" / "tearsheet.json").is_file()
    assert (tmp_path / "out" / "tearsheet.html").is_file()
    # a default run is recorded as such, which the holdout requires, at the paper capital
    assert json.loads(rows[-1]["params_json"])["capital"] == "default"
    sheet = json.loads((tmp_path / "out" / "tearsheet.json").read_text(encoding="utf-8"))
    assert Decimal(str(sheet["capital"])) == Decimal(1_000_000)


def _no_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = pl.DataFrame(
        schema={
            "symbol": pl.String,
            "kind": pl.String,
            "ex_date": pl.Date,
            "factor": pl.Float64,
            "amount": pl.Float64,
            "status": pl.String,
            "as_of": pl.Date,
            "series": pl.String,
        }
    )
    monkeypatch.setattr(corporate_actions, "read_actions", lambda _d: empty)


def test_an_empty_mlflow_meta_file_is_a_plain_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(tmp_path / "data")
    _no_actions(monkeypatch)
    monkeypatch.setattr(liquidity_universe, "store_coverage", lambda _d: Coverage.FULL)
    experiment = tmp_path / "data" / "mlruns" / "123"
    experiment.mkdir(parents=True)
    (experiment / "meta.yaml").write_bytes(b"")
    code, output = _invoke(tmp_path / "data", tmp_path / "out", monkeypatch)
    assert code == 1
    assert "FAILED:" in output and "meta.yaml" in output
    assert ledger.read(tmp_path / "trial_ledger.csv") == []
