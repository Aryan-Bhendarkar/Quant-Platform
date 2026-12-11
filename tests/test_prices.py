"""Bhavcopy parsing and the prices_daily store. Rows below are made-up values."""

import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest

from qp.data.bhavcopy import SCHEMA, BhavcopyError, parse
from qp.data.store import ConflictError, import_file, read_prices, scan_prices

OLD_HEADER = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,"
OLD_ROW = "AAA,EQ,10,12,9,11,11.1,10.5,100,1100.5,3-JAN-2005,"
NEW_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,"
    "FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,"
    "PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,"
    "TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)
NEW_ROW = (
    "2026-12-07,2026-12-07,CM,NSE,STK,1,INTEST000001,AAA,EQ,,,,,TEST,20.00,22.00,19.00,21.00,"
    "21.05,20.50,,21.00,,,500,10500.00,7,F1,1,,,,,"
)


def write(path: Path, *lines: str) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def old_file(folder: Path, *rows: str) -> Path:
    return write(folder / "cm03JAN2005bhav.csv", OLD_HEADER, *(rows or (OLD_ROW,)))


def new_file(folder: Path, *rows: str) -> Path:
    name = "BhavCopy_NSE_CM_0_0_0_20261207_F_0000.csv"
    return write(folder / name, NEW_HEADER, *(rows or (NEW_ROW,)))


def test_parses_old_format(tmp_path: Path) -> None:
    row = parse(old_file(tmp_path)).row(0, named=True)
    assert row["date"] == date(2005, 1, 3)
    assert (row["symbol"], row["series"], row["isin"], row["trades"]) == ("AAA", "EQ", None, None)
    assert (row["open"], row["high"], row["low"], row["close"]) == (10.0, 12.0, 9.0, 11.0)
    assert (row["volume"], row["turnover"]) == (100, 1100.5)


def test_parses_current_format(tmp_path: Path) -> None:
    row = parse(new_file(tmp_path)).row(0, named=True)
    assert row["date"] == date(2026, 12, 7)
    assert (row["symbol"], row["isin"], row["trades"]) == ("AAA", "INTEST000001", 7)
    assert (row["close"], row["prev_close"], row["volume"]) == (21.0, 20.5, 500)


def test_as_of_is_when_the_close_became_known(tmp_path: Path) -> None:
    as_of = parse(old_file(tmp_path))["as_of"][0]
    assert as_of == datetime(2005, 1, 3, 11, 0, tzinfo=UTC)  # 16:30 IST


def test_reads_a_zip(tmp_path: Path) -> None:
    csv = old_file(tmp_path)
    archive = tmp_path / "cm03JAN2005bhav.csv.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.write(csv, csv.name)
    assert parse(archive).height == 1


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        ("AAA,EQ,0,12,9,11,11,10,100,1,3-JAN-2005,", "non-positive"),
        ("AAA,EQ,10,8,9,11,11,10,100,1,3-JAN-2005,", "high below low"),
        ("AAA,EQ,10,12,9,,11,10,100,1,3-JAN-2005,", "missing"),
        ("AAA,EQ,10,12,9,11,11,10,100,1,4-JAN-2005,", "file name"),
    ],
)
def test_rejects_bad_rows(tmp_path: Path, row: str, problem: str) -> None:
    with pytest.raises(BhavcopyError, match=problem):
        parse(old_file(tmp_path, row))


def test_rejects_duplicates_empty_and_unknown_files(tmp_path: Path) -> None:
    with pytest.raises(BhavcopyError, match="duplicate"):
        parse(old_file(tmp_path, OLD_ROW, OLD_ROW))
    with pytest.raises(BhavcopyError, match="no rows"):
        parse(write(tmp_path / "empty.csv", OLD_HEADER))
    with pytest.raises(BhavcopyError, match="not a bhavcopy"):
        parse(write(tmp_path / "other.csv", "a,b", "1,2"))


def test_import_stores_by_year_and_keeps_the_raw_file(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = old_file(tmp_path)
    assert import_file(source, data) == 1
    import_file(new_file(tmp_path), data)
    assert (data / "prices_daily" / "year=2005" / "prices.parquet").is_file()
    assert (data / "prices_daily" / "year=2026" / "prices.parquet").is_file()
    assert (data / "raw" / "bhavcopy" / "2005" / source.name).read_bytes() == source.read_bytes()
    assert read_prices(data).sort("date")["date"].to_list() == [
        date(2005, 1, 3),
        date(2026, 12, 7),
    ]


def test_reimporting_a_day_changes_nothing(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = old_file(tmp_path)
    import_file(source, data)
    stored = data / "prices_daily" / "year=2005" / "prices.parquet"
    before = (stored.read_bytes(), stored.stat().st_mtime_ns)
    assert import_file(source, data) == 0
    assert (stored.read_bytes(), stored.stat().st_mtime_ns) == before


def test_changed_data_for_a_stored_day_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    import_file(old_file(tmp_path), data)
    revised = old_file(tmp_path, OLD_ROW.replace(",11,11.1,", ",11.5,11.1,"))
    with pytest.raises(ConflictError, match="2005-01-03"):
        import_file(revised, data)
    assert read_prices(data)["close"].to_list() == [11.0]


def test_second_day_in_a_year_is_appended(tmp_path: Path) -> None:
    data = tmp_path / "data"
    import_file(old_file(tmp_path), data)
    next_day = write(
        tmp_path / "cm04JAN2005bhav.csv",
        OLD_HEADER,
        OLD_ROW.replace("3-JAN-2005", "4-JAN-2005"),
    )
    assert import_file(next_day, data) == 1
    assert read_prices(data).select(pl.len()).item() == 2


def test_rows_carry_their_source(tmp_path: Path) -> None:
    data = tmp_path / "data"
    import_file(old_file(tmp_path), data)
    assert read_prices(data)["source"].to_list() == ["nse_manual"]


def test_a_year_file_written_before_the_source_column_reads_as_official(tmp_path: Path) -> None:
    data = tmp_path / "data"
    import_file(old_file(tmp_path), data)
    stored = data / "prices_daily" / "year=2005" / "prices.parquet"
    pl.read_parquet(stored).drop("source").write_parquet(stored)
    assert read_prices(data)["source"].to_list() == ["nse_manual"]
    assert scan_prices(data).collect().columns == list(SCHEMA)


def third_party_day(data: Path, rows: pl.DataFrame, source: str = "tejhq") -> None:
    stored = data / "prices_daily" / "year=2026" / "prices.parquet"
    stored.parent.mkdir(parents=True, exist_ok=True)
    rows.with_columns(pl.lit(source).alias("source")).write_parquet(stored)


SME_ROW = NEW_ROW.replace(",AAA,EQ,", ",SSS,SM,")


def test_an_official_file_replaces_a_matching_third_party_day(tmp_path: Path) -> None:
    data = tmp_path / "data"
    official = new_file(tmp_path, NEW_ROW, SME_ROW)
    third_party_day(data, parse(official).filter(pl.col("series") == "EQ"))

    assert import_file(official, data) == 2
    stored = read_prices(data).sort("symbol")
    assert stored.select("symbol", "source").rows() == [
        ("AAA", "nse_manual"),
        ("SSS", "nse_manual"),
    ]
    assert (data / "raw" / "bhavcopy" / "2026" / official.name).is_file()


def test_an_official_file_that_differs_from_a_third_party_day_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    official = new_file(tmp_path, NEW_ROW, SME_ROW)
    third_party_day(
        data,
        parse(official).filter(pl.col("series") == "EQ").with_columns(pl.lit(21.5).alias("close")),
    )
    with pytest.raises(ConflictError, match=r"1 of 1 .* differ"):
        import_file(official, data)
    assert read_prices(data)["source"].to_list() == ["tejhq"]
    assert not (data / "raw" / "bhavcopy" / "2026" / official.name).exists()


def test_an_official_file_missing_a_third_party_row_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    official = new_file(tmp_path, NEW_ROW)
    extra = parse(official).with_columns(pl.lit("BBB").alias("symbol"))
    third_party_day(data, pl.concat([parse(official), extra]))
    with pytest.raises(ConflictError, match="not in"):
        import_file(official, data)


def test_a_differing_official_day_is_still_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    import_file(new_file(tmp_path), data)
    with pytest.raises(ConflictError, match="2026-12-07"):
        import_file(new_file(tmp_path, NEW_ROW, SME_ROW), data)
