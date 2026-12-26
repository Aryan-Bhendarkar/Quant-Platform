"""Hand-recorded corporate actions (ADR 0022): actions no NSE file we hold carries."""

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from qp import cli
from qp.data import corporate_actions as ca
from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year

BEFORE, EX, AFTER = date(2019, 12, 18), date(2019, 12, 19), date(2019, 12, 20)


def _prices(closes: list[float], symbol: str = "NIFTYBEES") -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": [BEFORE, EX, AFTER],
            "symbol": [symbol] * 3,
            "series": ["EQ"] * 3,
            "close": closes,
            "volume": [100] * 3,
        }
    )


SHOWN = [1292.54, 130.2, 130.34]


def _nse(
    purpose: str, ex: date, face_value: float = 1.0, symbol: str = "NIFTYBEES"
) -> pl.DataFrame:
    """One row as `read_nse_files` returns it. Made up: no NSE file we hold has these."""
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "company": [""],
            "series": ["EQ"],
            "purpose": [purpose],
            "face_value": [face_value],
            "ex_date": [ex],
            "source": ["CF-CA-equities.csv"],
        }
    )


def _build(
    *nse: pl.DataFrame, closes: list[float] = SHOWN, history: pl.DataFrame | None = None
) -> pl.DataFrame:
    raw = pl.concat([*nse, ca.read_recorded()])
    return ca.build_actions(raw, history, _prices(closes)).frame


def _recorded(table: pl.DataFrame) -> pl.DataFrame:
    return table.filter(pl.col("source") == ca.RECORDED_FILE.name)


def test_the_tracked_file_records_the_niftybees_split_dated_on_its_ex_date() -> None:
    row = _build().filter(pl.col("symbol") == "NIFTYBEES").row(0, named=True)
    assert (row["kind"], row["status"], row["factor"]) == ("split", ca.APPLIED, pytest.approx(0.1))
    assert (row["ex_date"], row["as_of"]) == (EX, EX)
    assert row["source"] == ca.RECORDED_FILE.name


def test_every_tracked_row_states_its_evidence() -> None:
    frame = pl.read_csv(ca.RECORDED_FILE, infer_schema=False, comment_prefix="#")
    assert all(text and text.strip() for text in frame["evidence"])


def test_the_split_adjusts_nothing_before_its_ex_date_is_reached() -> None:
    prices = _prices([1292.54, 130.2, 130.34])
    table = _build()
    early = ca.adjusted_prices(prices, table, BEFORE)
    assert early["adj_close"].to_list() == [1292.54]
    on_day = ca.adjusted_prices(prices, table, EX)
    assert on_day["adj_close"].to_list() == pytest.approx([129.254, 130.2])


def test_a_recorded_split_the_prices_show_stays_applied() -> None:
    assert _build()["status"].to_list() == [ca.APPLIED]


@pytest.mark.parametrize(
    "closes",
    [
        [1292.54, 1290.0, 130.2],  # the jump is a day later: wrong ex-date
        [1292.54, 646.0, 646.0],  # another ratio
    ],
)
def test_a_recorded_split_the_prices_do_not_show_is_rejected(closes: list[float]) -> None:
    out = _build(closes=closes)
    assert out["status"].to_list() == [ca.REJECTED]
    assert "stored prices" in out["reason"][0]


def test_a_recorded_split_with_no_price_on_its_ex_date_is_rejected() -> None:
    prices = _prices(SHOWN).filter(pl.col("date") != EX)
    out = ca.build_actions(ca.read_recorded(), prices=prices).frame
    assert out["status"].to_list() == [ca.REJECTED]


def test_a_recorded_action_on_a_symbol_the_store_does_not_hold_is_left_out() -> None:
    prices = _prices([10.0, 1.0, 1.0], symbol="ABC")
    assert ca.build_actions(ca.read_recorded(), prices=prices).frame.is_empty()


def test_without_prices_to_check_it_no_recorded_row_is_built() -> None:
    assert ca.build_actions(ca.read_recorded()).frame.is_empty()


def test_rows_from_nse_files_are_not_checked_against_prices() -> None:
    raw = _nse("Face Value Split From Rs 10/- To Re 1/-", EX)
    out = ca.build_actions(raw, prices=_prices([1292.54, 1290.0, 1291.0])).frame
    assert out["status"].to_list() == [ca.APPLIED]


@pytest.mark.parametrize(
    ("purpose", "ex"),
    [
        ("Face Value Split From Rs 10/- To Re 1/-", AFTER),  # NSE dates it a day later
        ("Bonus 9:1", EX),  # NSE words the same event as a bonus
    ],
)
def test_an_nse_action_nearby_replaces_the_recorded_one(purpose: str, ex: date) -> None:
    table = _build(_nse(purpose, ex))
    assert _recorded(table)["status"].to_list() == [ca.REJECTED]
    assert "another applied split or bonus" in _recorded(table)["reason"][0]
    adjusted = ca.adjusted_prices(_prices(SHOWN), table, AFTER)
    assert adjusted["adj_close"][0] == pytest.approx(129.254)  # once, not twice (12.93)


def test_an_nse_action_months_away_does_not_reject_the_recorded_one() -> None:
    table = _build(_nse("Bonus 1:1", date(2019, 6, 3)))
    assert _recorded(table)["status"].to_list() == [ca.APPLIED]


def test_an_nse_action_filed_under_a_later_symbol_of_the_same_security_counts() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["NIFTYBEES", "NEWNAME"],
            "valid_from": [date(2005, 1, 3), date(2022, 1, 3)],
            "valid_to": [date(2022, 1, 2), None],
            "as_of": [date(2005, 1, 3), date(2022, 1, 3)],
        }
    )
    other = _nse("Bonus 9:1", AFTER, symbol="NEWNAME")
    table = _build(other, history=history)
    assert _recorded(table)["status"].to_list() == [ca.REJECTED]


@pytest.mark.parametrize(
    ("nse", "closes"),
    [
        # the recorded split is not shown by the prices: the face value was Rs 10 all along
        ([_nse("Dividend-5%", date(2019, 8, 1), face_value=10.0)], [1292.54, 1290.0, 1291.0]),
        # the NSE row replaces the recorded one: the split counts once
        (
            [
                _nse("Dividend-5%", date(2019, 8, 1)),
                _nse("Face Value Split From Rs 10/- To Re 1/-", AFTER),
            ],
            SHOWN,
        ),
    ],
)
def test_a_rejected_recorded_split_does_not_rescale_an_earlier_percent_dividend(
    nse: list[pl.DataFrame], closes: list[float]
) -> None:
    dividend = _build(*nse, closes=closes).filter(pl.col("kind") == "dividend")
    assert dividend.select("status", "amount").rows() == [(ca.APPLIED, pytest.approx(0.5))]


def test_actions_applies_the_recorded_split_instead_of_inferring_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    closes = [1292.54, 130.2, 130.34]
    columns = {name: pl.Series(name, [None] * 3, dtype=t) for name, t in SCHEMA.items()}
    prices = pl.DataFrame(columns).with_columns(
        pl.Series("date", [BEFORE, EX, AFTER], dtype=pl.Date),
        pl.lit("NIFTYBEES").alias("symbol"),
        pl.lit("EQ").alias("series"),
        *[pl.Series(name, closes, dtype=pl.Float64) for name in ("open", "high", "low", "close")],
    )
    write_year(tmp_path, 2019, prices)
    folder = tmp_path / "raw" / "corporate_actions" / "equity"
    folder.mkdir(parents=True)
    (folder / "CF-CA-equities-2019.csv").write_text(
        '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE"\n'
        '"ZZZ","Zzz Ltd","EQ","Annual General Meeting","10","04-Mar-2019"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(cli.app, ["data", "actions"])
    assert result.exit_code == 0, result.output
    assert "recorded by hand: 1 applied, 0 rejected" in result.output
    table = pl.read_parquet(tmp_path / "reference" / ca.TABLE_NAME)
    assert table.select("symbol", "kind", "status").rows() == [("NIFTYBEES", "split", "applied")]
