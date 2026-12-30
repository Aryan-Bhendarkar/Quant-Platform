"""Sector labels: NSE's industry column, plus a dated override list for companies that changed
sector (owner decision 2026-12-29)."""

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest

from qp.data import sectors as sec

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=UTC)
HEADER = "Company Name,Industry,Symbol,Series,ISIN Code\n"
LIST = HEADER + (
    "Eternal Ltd.,Consumer Services,ETERNAL,EQ,INE758T01015\n"
    "Infosys Ltd.,Information Technology,INFY,EQ,INE009A01021\n"
    "New Owner Ltd.,Healthcare,REUSED,EQ,INE000000002\n"
)


def history() -> pl.DataFrame:
    rows = [
        ("S1", "ZOMATO", "INE758T01015", date(2021, 7, 23), date(2025, 4, 8)),
        ("S1", "ETERNAL", "INE758T01015", date(2025, 4, 9), None),
        ("S2", "INFY", "INE009A01021", date(2011, 6, 29), None),
        ("S3", "REUSED", "INE000000001", date(2005, 1, 3), date(2012, 12, 31)),
        ("S4", "REUSED", "INE000000002", date(2015, 1, 1), None),
    ]
    return pl.DataFrame(
        rows,
        schema={
            "security_id": pl.String,
            "symbol": pl.String,
            "isin": pl.String,
            "valid_from": pl.Date,
            "valid_to": pl.Date,
        },
        orient="row",
    )


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def labels(tmp_path: Path, overrides: str = "symbol,sector,from,to\n") -> sec.Sectors:
    listed = sec.read_list(write(tmp_path, "list.csv", LIST))
    path = write(tmp_path, "over.csv", overrides)
    return sec.Sectors(listed, history(), sec.read_overrides(path))


def test_an_old_ticker_takes_the_label_of_the_same_company(tmp_path: Path) -> None:
    assert labels(tmp_path).of("ZOMATO", date(2022, 1, 3)) == "Consumer Services"


def test_a_reused_ticker_does_not_lend_the_new_company_s_sector_to_the_old(tmp_path: Path) -> None:
    found = labels(tmp_path)
    assert found.of("REUSED", date(2010, 1, 4)) is None
    assert found.of("REUSED", date(2016, 1, 4)) == "Healthcare"
    assert found.of("REUSED", date(2013, 6, 3)) is None


def test_an_unknown_ticker_has_no_sector(tmp_path: Path) -> None:
    assert labels(tmp_path).of("NOPE", date(2016, 1, 4)) is None


def test_an_override_under_the_new_name_covers_the_old_one_inside_its_dates(tmp_path: Path) -> None:
    found = labels(
        tmp_path,
        "# comment\nsymbol,sector,from,to\nETERNAL,Information Technology,2021-07-23,2022-12-31\n",
    )
    assert found.of("ZOMATO", date(2022, 12, 31)) == "Information Technology"
    assert found.of("ZOMATO", date(2023, 1, 2)) == "Consumer Services"
    assert found.of("ETERNAL", date(2022, 1, 3)) is None  # that ticker did not exist yet


@pytest.mark.parametrize(
    "rows",
    [
        "INFY,Healthcare,2020-01-01,2019-01-01\n",
        "INFY,,2020-01-01,\n",
        "INFY,Healthcare,,\n",
        "INFY,Healthcare,2020-01-01,\nINFY,Consumer Services,2021-01-01,\n",
        "INFY,Information technology,2020-01-01,\n",
        "INFYY,Healthcare,2020-01-01,\n",
        "REUSED,Healthcare,2005-01-01,\n",
    ],
)
def test_a_bad_override_list_is_refused(tmp_path: Path, rows: str) -> None:
    with pytest.raises(sec.SectorError):
        labels(tmp_path, "symbol,sector,from,to\n" + rows)


def test_overlapping_overrides_under_two_names_of_one_company_are_refused(tmp_path: Path) -> None:
    with pytest.raises(sec.SectorError):
        labels(
            tmp_path,
            "symbol,sector,from,to\n"
            "ZOMATO,Information Technology,2021-07-23,\n"
            "ETERNAL,Healthcare,2022-01-01,\n",
        )


@pytest.mark.parametrize(
    "text",
    [
        "<!DOCTYPE html><html></html>",
        HEADER,
        HEADER + "A Ltd.,,A,EQ,INE000000003\n",
        HEADER + "A Ltd.,Power,A,EQ,INE000000003\nA Ltd.,Power,A,EQ,INE000000003\n",
    ],
)
def test_a_file_that_is_not_a_constituent_list_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(sec.SectorError):
        sec.read_list(write(tmp_path, "bad.csv", text))


def test_import_keeps_the_original_file_and_writes_the_table(tmp_path: Path) -> None:
    source = write(tmp_path, "download.csv", LIST)
    assert sec.import_list(tmp_path, source, now=NOW) == 3
    stored = pl.read_parquet(tmp_path / "reference" / "sectors.parquet")
    assert stored["list_date"].unique().to_list() == [NOW.date()]
    kept = list((tmp_path / "raw" / "sectors").glob("*.csv"))
    assert [p.read_bytes() for p in kept] == [source.read_bytes()]


def test_coverage_counts_labelled_names_by_month_and_stops_before_the_holdout(
    tmp_path: Path,
) -> None:
    universe = pl.DataFrame(
        {
            "asof": [date(2016, 1, 29)] * 2 + [date(2025, 1, 31)],
            "symbol": ["INFY", "NOPE", "INFY"],
        }
    )
    report = sec.coverage(universe, labels(tmp_path), before=date(2025, 1, 1))
    assert report.to_dicts() == [
        {"asof": date(2016, 1, 29), "names": 2, "labelled": 1, "share": 0.5}
    ]


def built(tmp_path: Path, rows: str) -> sec.Sectors:
    listed = sec.read_list(write(tmp_path, "l.csv", HEADER + rows))
    return sec.Sectors(listed, history(), [])


def test_a_company_renamed_after_the_master_was_built_is_found_under_the_new_ticker(
    tmp_path: Path,
) -> None:
    found = built(tmp_path, "A,Information Technology,INFYNEW,EQ,INE009A01021\n")
    assert found.of("INFYNEW", date(2026, 12, 30)) == "Information Technology"
    assert found.of("INFY", date(2020, 1, 1)) == "Information Technology"


def test_a_relisted_ticker_is_labelled_after_its_last_spell(tmp_path: Path) -> None:
    found = built(tmp_path, "A,Power,HELD,EQ,INE555A01011\n")
    old = history().vstack(
        pl.DataFrame(
            [("S9", "HELD", "INE555A01011", date(2005, 1, 3), date(2023, 1, 2))],
            schema=history().schema,
            orient="row",
        )
    )
    found = sec.Sectors(sec.read_list(tmp_path / "l.csv"), old, [])
    assert found.of("HELD", date(2026, 6, 1)) == "Power"


def test_a_ticker_now_used_by_another_issuer_does_not_label_the_old_company(
    tmp_path: Path,
) -> None:
    found = built(tmp_path, "A,Healthcare,INFY,EQ,INE999Z01011\n")
    assert found.of("INFY", date(2015, 1, 1)) is None
    assert found.unmatched == ["INFY"]
    split = built(tmp_path, "A,Healthcare,INFY,EQ,INE009A01039\n")
    assert split.of("INFY", date(2015, 1, 1)) == "Healthcare"


def test_the_caller_s_security_id_settles_a_day_with_no_spell(tmp_path: Path) -> None:
    found = labels(tmp_path)
    assert found.of("ZOMATO", date(2025, 4, 30), security_id="S1") == "Consumer Services"


@pytest.mark.parametrize(
    "rows",
    ["Foo, Ltd.,Healthcare,FOO,EQ,INE999Z01011\n", "A Ltd.,Power,A,EQ,NOTANISIN\n"],
)
def test_a_shifted_or_bad_row_is_refused(tmp_path: Path, rows: str) -> None:
    with pytest.raises(sec.SectorError):
        sec.read_list(write(tmp_path, "bad.csv", HEADER + rows))


def test_placeholder_rows_are_left_out(tmp_path: Path) -> None:
    rows = "A Ltd.,Power,A,EQ,INE000000003\nDummy,Power,DUMMYABC,EQ,DUMABC01\n"
    assert sec.read_list(write(tmp_path, "d.csv", HEADER + rows))["symbol"].to_list() == ["A"]


def test_a_much_smaller_list_does_not_silently_replace_the_table(tmp_path: Path) -> None:
    sec.import_list(tmp_path, write(tmp_path, "full.csv", LIST), now=NOW)
    small = write(tmp_path, "small.csv", HEADER + "A Ltd.,Power,A,EQ,INE000000003\n")
    with pytest.raises(sec.SectorError):
        sec.import_list(tmp_path, small, now=NOW)
    assert sec.import_list(tmp_path, small, now=NOW, allow_smaller=True) == 1


def test_the_shipped_override_list_parses() -> None:
    sec.read_overrides(sec.OVERRIDES_FILE)
