"""Point-in-time risk flags from REG_IND files (P1-11)."""

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from qp.cli import app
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


def _prev(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


CAL = {"next_session": _next, "previous_session": _prev}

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
        rf.flags_at(flags, date(2026, 12, 8), **CAL)
    on_9th = rf.flags_at(flags, date(2026, 12, 9), **CAL)
    assert set(on_9th["symbol"]) == {"BBB", "CCC"}
    assert (on_9th["as_of"] <= date(2026, 12, 8)).all()
    # The 9th's file (AAA entered GSM) is usable only from the 10th.
    on_10th = rf.flags_at(flags, date(2026, 12, 10), **CAL)
    assert "AAA" in set(on_10th["symbol"])
    assert "BBB" not in set(on_10th["symbol"])  # cleared in the later snapshot
    for asof in (date(2026, 12, 9), date(2026, 12, 10)):
        assert (rf.flags_at(flags, asof, **CAL)["valid_from"] <= asof).all()


def test_no_snapshot_or_stale_snapshot_is_an_error_not_clear(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 7), **CAL)
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2027, 3, 1), **CAL)


def test_staleness_default_rule_boundary_and_weekend(tmp_path: Path) -> None:
    flags = _flags(tmp_path)  # snapshots 2026-12-08 (Tue) and 2026-12-09 (Wed)
    # Newest 9th: Thu 10th is the next session (previous session = 9th): fine.
    assert not rf.flags_at(flags, date(2026, 12, 10), **CAL).is_empty()
    # Fri 11th needs the 10th's file; the newest usable is the 9th: one session missed.
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 11), **CAL)
    # Staleness counts from as_of (9th), not valid_from (10th): same answer, both rules agree
    # that the Fri 11th is exactly one session too old.
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 12), **CAL)  # Saturday: last session Fri 11th


def test_weekend_and_holiday_gap_do_not_break_the_nightly_job(tmp_path: Path) -> None:
    folder = tmp_path / "raw" / "surveillance" / "reg_ind"
    _file(folder, "101226", ROWS)  # Thursday
    _file(folder, "111226", ROWS)  # Friday 2026-12-11
    flags = rf.build(tmp_path, next_session=_next)
    for asof in (date(2026, 12, 12), date(2026, 12, 13)):  # weekend: Thursday's file suffices
        assert not rf.flags_at(flags, asof, **CAL).is_empty()
    # Mon 14th needs the previous session (Fri 11th): present.
    assert not rf.flags_at(flags, date(2026, 12, 14), **CAL).is_empty()
    # Tue 15th needs Mon's file: missing, so unknown.
    with pytest.raises(rf.FlagsUnavailable):
        rf.flags_at(flags, date(2026, 12, 15), **CAL)


def test_unknown_symbol_is_not_clear(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    asof = date(2026, 12, 10)  # snapshot of the 9th holds AAA and CCC only
    assert rf.flagged_symbols(flags, asof, {"gsm_stage"}, universe={"AAA"}, **CAL) == {"AAA"}
    with pytest.raises(rf.UnknownSymbols) as caught:
        rf.flagged_symbols(flags, asof, {"gsm_stage"}, universe={"AAA", "ZZZ"}, **CAL)
    assert caught.value.symbols == {"ZZZ"}
    assert isinstance(caught.value, rf.FlagsUnavailable)  # fail-safe: also caught as unknown
    # A symbol that is clear (in the snapshot, unflagged) is fine.
    clear = _file(tmp_path / "x", "081226", ROWS)
    assert "AAA" in rf.parse_reg_ind(clear, next_session=_next).symbols


def test_status_other_than_active_is_a_flag(tmp_path: Path) -> None:
    rows = ["NA,AAA,N,S,EQ,100,100,100,100,100,100,100,", ROWS[0]]
    snap = rf.parse_reg_ind(_file(tmp_path, "081226", rows), next_session=_next)
    got = {(r["symbol"], r["flag"]): r["value"] for r in snap.rows.iter_rows(named=True)}
    assert got == {("AAA", "status"): "S"}
    assert snap.symbols == {"AAA"}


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
    got = rf.flagged_symbols(
        flags, date(2026, 12, 9), {"gsm_stage"}, universe={"AAA", "BBB", "CCC"}, **CAL
    )
    assert got == {"BBB"}
    assert isinstance(rf.flags_at(flags, date(2026, 12, 9), **CAL), pl.DataFrame)


def test_cli_flags_on_tmp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _file(tmp_path / "raw" / "surveillance" / "reg_ind", "081226", ROWS)
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["data", "flags", "--asof", "2026-12-09"])
    assert result.exit_code == 0, result.output
    assert "1 snapshot(s)" in result.output
    assert "gsm_stage: 1" in result.output
    assert "flag rows in force on 2026-12-09" in result.output
    assert (tmp_path / rf.SNAPSHOTS_FILE).exists()
    stale = CliRunner().invoke(app, ["data", "flags", "--asof", "2026-12-11"])
    assert stale.exit_code == 1
