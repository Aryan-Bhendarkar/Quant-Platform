"""Point-in-time risk flags from REG_IND files (P1-11)."""

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from qp.data import risk_flags as rf

HEADER = (
    "ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,"
    "Long_Term_Additional_Surveillance_Measure (Long Term ASM),"
    "Short_Term_Additional_Surveillance_Measure (Short Term ASM),ESM,"
    "Insolvency_Resolution_Process(IRP),Pledge,Under BZ/SZ Series,Filler4"
)


def _file(folder: Path, day: str, rows: list[str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"REG_IND{day}.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    return path


def _next(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


ROWS = [
    "NA,AAA,N,A,EQ,100,100,100,100,100,100,100,",
    "NA,BBB,N,A,EQ,2,100,1,100,100,100,100,",
    "NA,CCC,N,A,BZ,100,4,100,1,0,1,0,",
]


def test_parse_keeps_only_flagged_values_verbatim(tmp_path: Path) -> None:
    path = _file(tmp_path, "081226", ROWS)
    snap = rf.parse_reg_ind(path, next_session=_next)
    got = {(r["symbol"], r["flag"]): r["value"] for r in snap.rows.iter_rows(named=True)}
    assert got[("BBB", "gsm_stage")] == "2"
    assert got[("BBB", "asm_short_term")] == "1"
    assert got[("CCC", "irp")] == "0"
    assert got[("CCC", "series")] == "BZ"
    assert not any(symbol == "AAA" for symbol, _ in got)
    assert ("BBB", "series") not in got  # EQ is the normal series
    assert all(not flag.startswith("filler") for _, flag in got)


def test_dates_known_on_day_usable_next_session(tmp_path: Path) -> None:
    snap = rf.parse_reg_ind(_file(tmp_path, "081226", ROWS), next_session=_next)
    assert set(snap.rows["as_of"]) == {date(2026, 12, 8)}
    assert set(snap.rows["valid_from"]) == {date(2026, 12, 9)}
    assert snap.as_of == date(2026, 12, 8)
    assert set(snap.rows.columns) == {"symbol", "flag", "value", "valid_from", "as_of", "source"}
    assert snap.rows["source"][0] == "REG_IND081226.csv"


def test_bad_file_name_or_columns_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "REG_INDxx.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(rf.RiskFlagError):
        rf.parse_reg_ind(bad, next_session=_next)
    other = tmp_path / "REG_IND081226.csv"
    other.write_text("Symbol,Series\nAAA,EQ\n")
    with pytest.raises(rf.RiskFlagError):
        rf.parse_reg_ind(other, next_session=_next)


def _flags(tmp_path: Path) -> rf.RiskFlags:
    folder = tmp_path / "raw" / "surveillance" / "reg_ind"
    _file(folder, "081226", ROWS)
    _file(folder, "091226", ["NA,AAA,N,A,EQ,3,100,100,100,100,100,100,", ROWS[2]])
    return rf.build(tmp_path, next_session=_next)


@pytest.mark.leakage
def test_flag_with_as_of_after_asof_is_invisible(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    # Known on Tue 8th: usable from Wed 9th, not on the 8th itself.
    with pytest.raises(rf.FlagsUnavailable):  # unknown on the 8th, not "clear"
        rf.flags_at(flags, date(2026, 12, 8), max_age_days=30)
    on_9th = rf.flags_at(flags, date(2026, 12, 9), max_age_days=30)
    assert set(on_9th["symbol"]) == {"BBB", "CCC"}
    assert (on_9th["as_of"] <= date(2026, 12, 8)).all()
    # The 9th's file (AAA entered GSM) is usable only from the 10th.
    on_10th = rf.flags_at(flags, date(2026, 12, 10), max_age_days=30)
    assert "AAA" in set(on_10th["symbol"])
    assert "BBB" not in set(on_10th["symbol"])  # cleared in the later snapshot
    for asof in (date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)):
        assert (rf.flags_at(flags, asof, max_age_days=30)["valid_from"] <= asof).all()


def test_no_snapshot_or_stale_snapshot_is_an_error_not_clear(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 7), max_age_days=30)
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2027, 3, 1), max_age_days=7)


def test_save_load_roundtrip_and_empty_dir(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    rf.save(flags, tmp_path)
    again = rf.load(tmp_path)
    assert again.rows.sort(["symbol", "flag", "as_of"]).equals(
        flags.rows.sort(["symbol", "flag", "as_of"])
    )
    assert again.snapshots.equals(flags.snapshots)
    with pytest.raises(rf.FlagsUnavailable):
        rf.build(tmp_path / "nothing", next_session=_next)


def test_flagged_symbols_filters_by_flag(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    got = rf.flagged_symbols(flags, date(2026, 12, 9), {"gsm_stage"}, max_age_days=30)
    assert got == {"BBB"}
    assert isinstance(rf.flags_at(flags, date(2026, 12, 9), max_age_days=30), pl.DataFrame)
