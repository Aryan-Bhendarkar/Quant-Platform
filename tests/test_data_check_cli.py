"""`qp data actions` and `qp data check` (P0-05). Every symbol and number below is made up."""

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from qp import cli
from qp.data import corporate_actions as ca
from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year

DAY0 = date(2020, 3, 2)
RAW_HEADER = (
    '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE",'
    '"BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"\n'
)


def _store(data_dir: Path, closes: list[float]) -> None:
    n = len(closes)
    columns = {name: pl.Series(name, [None] * n, dtype=t) for name, t in SCHEMA.items()}
    frame = pl.DataFrame(columns).with_columns(
        pl.Series("date", [DAY0 + timedelta(days=i) for i in range(n)], dtype=pl.Date),
        pl.lit("ABC").alias("symbol"),
        pl.lit("EQ").alias("series"),
        *[pl.Series(name, closes, dtype=pl.Float64) for name in ("open", "high", "low", "close")],
    )
    write_year(data_dir, 2020, frame)


def _raw(data_dir: Path, rows: str) -> None:
    folder = data_dir / "raw" / "corporate_actions" / "equity"
    folder.mkdir(parents=True)
    (folder / "CF-CA-equities-01-01-2020-to-31-12-2020.csv").write_text(
        RAW_HEADER + rows, encoding="utf-8-sig"
    )


def _run(monkeypatch: pytest.MonkeyPatch, data_dir: Path, *args: str) -> tuple[int, str]:
    monkeypatch.setenv("QP_DATA_DIR", str(data_dir))
    result = CliRunner().invoke(cli.app, ["data", *args])
    return result.exit_code, result.output


def test_check_without_the_table_fails_and_says_how_to_build_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code, output = _run(monkeypatch, tmp_path, "check")
    assert code == 1
    assert "qp data actions" in output


def test_actions_then_check_passes_when_the_halving_has_its_bonus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _store(tmp_path, [100.0, 100.0, 50.0, 50.0])
    _raw(tmp_path, '"ABC","Abc Ltd","EQ","Bonus 1:1","10","04-Mar-2020","-","-","-"\n')
    code, output = _run(monkeypatch, tmp_path, "actions")
    assert code == 0, output
    table = pl.read_parquet(tmp_path / "reference" / ca.TABLE_NAME)
    assert table["status"].to_list() == ["applied"]
    code, output = _run(monkeypatch, tmp_path, "check")
    assert code == 0, output
    assert "explained by an applied action: 1" in output


def test_check_fails_on_a_jump_with_no_action_and_the_table_lists_it_as_inferred(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _store(tmp_path, [100.0, 100.0, 50.0, 50.0])
    _raw(tmp_path, '"ZZZ","Zzz Ltd","EQ","Annual General Meeting","10","04-Mar-2020","-","-","-"\n')
    assert _run(monkeypatch, tmp_path, "actions")[0] == 0
    table = pl.read_parquet(tmp_path / "reference" / ca.TABLE_NAME)
    assert table["status"].to_list() == ["inferred"]
    code, output = _run(monkeypatch, tmp_path, "check")
    assert code == 1
    assert "ABC" in output
    assert "looks like x0.5" in output


def test_check_fails_on_a_zero_price(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _store(tmp_path, [100.0, 0.0, 100.0])
    _raw(tmp_path, '"ABC","Abc Ltd","EQ","Annual General Meeting","10","04-Mar-2020","-","-","-"\n')
    assert _run(monkeypatch, tmp_path, "actions")[0] == 0
    code, output = _run(monkeypatch, tmp_path, "check")
    assert code == 1
    assert "zero, negative or missing prices" in output


def test_years_without_a_holiday_list_are_reported_unverified_not_passed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _store(tmp_path, [100.0, 101.0, 102.0])
    _raw(tmp_path, '"ABC","Abc Ltd","EQ","Annual General Meeting","10","04-Mar-2020","-","-","-"\n')
    _run(monkeypatch, tmp_path, "actions")
    code, output = _run(monkeypatch, tmp_path, "check")
    assert code == 0
    assert "UNVERIFIED" in output
