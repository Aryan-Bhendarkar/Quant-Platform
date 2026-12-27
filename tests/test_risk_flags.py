"""Point-in-time risk flags from REG_IND files (P1-11)."""

import hashlib
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from qp.cli import app
from qp.data import nse_files
from qp.data import risk_flags as rf
from qp.data.calendar import IST, CalendarError

HEADER = (
    "ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,"
    "Long_Term_Additional_Surveillance_Measure (Long Term ASM),"
    "Short_Term_Additional_Surveillance_Measure (Short Term ASM),ESM,"
    "Insolvency_Resolution_Process(IRP),Pledge,Under BZ/SZ Series,Filler4"
)


# The other columns the parser requires, "not applicable" in every row built by `_file`.
REST = [
    "Default",
    "ICA",
    "Unsolicited_SMS",
    "Add-on_PB",
    "Total Pledge",
    "Social Media Platforms",
    "Loss making",
    "The Overall encumbered share in the scrip is more than 50 Percent.",
    "Company has failed to pay Annual listing fee",
    "Derivative contracts in the scrip to be moved out of F and O",
]
COLUMNS = [*HEADER.split(","), *REST]


def _fill(folder: Path) -> list[str]:
    """Unflagged symbols, so that a file `build` will read is as long as a real one."""
    held = folder.parts[-3:] == rf.REG_IND_DIR.parts
    return [f"Z{i:04d}" for i in range(rf.MIN_SECURITIES)] if held else []


def _file(folder: Path, day: str, rows: list[str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"REG_IND{day}.csv"
    rows = [*rows, *(ROWS[0].replace("AAA", symbol) for symbol in _fill(folder))]
    padded = [",".join([row, *["100"] * len(REST)]) for row in rows]
    path.write_text("\n".join([",".join(COLUMNS), *padded]) + "\n", encoding="utf-8")
    return path


def _raw(folder: Path, columns: list[str], rows: list[list[str]]) -> Path:
    path = folder / "REG_IND081226.csv"
    rows = [*rows, *(_row(columns, Symbol=symbol) for symbol in _fill(folder))]
    lines = [",".join(f'"{cell}"' for cell in line) for line in [columns, *rows]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _row(columns: list[str], **cells: str) -> list[str]:
    plain = {
        "ScripCode": "NA",
        "Symbol": "AAA",
        "Nse Exclusive": "N",
        "Status": "A",
        "Series": "EQ",
        "Filler4": "",
    }
    return [cells.get(c, plain.get(c, "100")) for c in columns]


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


@pytest.mark.parametrize("column", ["Symbol", "Series", "Status", "GSM", *rf.FLAG_NAMES])
def test_missing_or_renamed_required_column_raises(tmp_path: Path, column: str) -> None:
    lower = column.lower()
    missing = [c for c in COLUMNS if c.lower() != lower]
    assert len(missing) == len(COLUMNS) - 1
    for columns in (missing, [*missing, f"{column} (new)"]):
        path = _raw(tmp_path, columns, [_row(columns)])
        with pytest.raises(rf.RiskFlagError):
            rf.parse_reg_ind(path, next_session=_next)


@pytest.mark.parametrize("column", ["GSM", "Pledge", "Loss making", "Series", "Status"])
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_known_cell_is_unknown_not_clear(tmp_path: Path, column: str, blank: str) -> None:
    path = _raw(tmp_path, COLUMNS, [_row(COLUMNS, **{column: blank})])
    rows = rf.parse_reg_ind(path, next_session=_next).rows
    name = rf.FLAG_NAMES.get(column.lower(), column.lower())
    assert [(r["symbol"], r["flag"], r["value"]) for r in rows.iter_rows(named=True)] == [
        ("AAA", name, "unknown")
    ]


def test_blank_symbol_raises(tmp_path: Path) -> None:
    path = _raw(tmp_path, COLUMNS, [_row(COLUMNS, Symbol=" ")])
    with pytest.raises(rf.RiskFlagError):
        rf.parse_reg_ind(path, next_session=_next)


def test_row_with_too_many_cells_raises(tmp_path: Path) -> None:
    path = _raw(tmp_path, COLUMNS, [[*_row(COLUMNS), "1"]])
    with pytest.raises(rf.RiskFlagError):
        rf.parse_reg_ind(path, next_session=_next)


def test_filler_column_holding_a_value_raises(tmp_path: Path) -> None:
    path = _raw(tmp_path, COLUMNS, [_row(COLUMNS), _row(COLUMNS, Symbol="BBB", Filler4="1")])
    with pytest.raises(rf.RiskFlagError, match="Filler4"):
        rf.parse_reg_ind(path, next_session=_next)


@pytest.mark.parametrize("extra", ["GSM", " gsm ", "gsm_stage", "STATUS", "Symbol"])
def test_duplicate_normalised_header_raises(tmp_path: Path, extra: str) -> None:
    columns = [*COLUMNS, extra]
    path = _raw(tmp_path, columns, [[*_row(COLUMNS), "100"]])
    with pytest.raises(rf.RiskFlagError, match="duplicate"):
        rf.parse_reg_ind(path, next_session=_next)


@pytest.mark.parametrize("names", [{"gsm"}, {"gsm_stage", "nope"}, {"new_measure"}, set()])
def test_flag_name_not_carried_by_the_snapshot_raises(tmp_path: Path, names: set[str]) -> None:
    flags = _flags(tmp_path)
    with pytest.raises(rf.UnknownFlags) as caught:
        rf.flagged_symbols(flags, date(2026, 12, 9), names, universe={"AAA"}, **CAL)
    assert isinstance(caught.value, rf.FlagsUnavailable)


def test_every_carried_name_is_accepted(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    names = {*rf.FLAG_NAMES.values(), "status", "series"}
    got = rf.flagged_symbols(flags, date(2026, 12, 9), names, universe={"AAA", "BBB"}, **CAL)
    assert got == {"BBB"}


def test_new_column_is_a_name_only_for_snapshots_that_carry_it(tmp_path: Path) -> None:
    folder = tmp_path / "raw" / "surveillance" / "reg_ind"
    folder.mkdir(parents=True)
    columns = [*COLUMNS, "New Measure"]
    _raw(folder, columns, [[*_row(COLUMNS), "1"]])
    _file(folder, "091226", [ROWS[0]])
    flags = rf.build(tmp_path, next_session=_next)
    ask = {"names": {"new_measure"}, "universe": {"AAA"}, **CAL}
    assert rf.flagged_symbols(flags, date(2026, 12, 9), **ask) == {"AAA"}
    with pytest.raises(rf.UnknownFlags):
        rf.flagged_symbols(flags, date(2026, 12, 10), **ask)


@pytest.mark.parametrize("stale", [rf.ROWS_FILE, rf.SNAPSHOTS_FILE])
@pytest.mark.parametrize("cell", ["3", "1"])  # "1": same row counts, different content
def test_load_rejects_files_from_different_builds(tmp_path: Path, stale: Path, cell: str) -> None:
    folder = tmp_path / "raw" / "surveillance" / "reg_ind"
    _file(folder, "081226", ROWS)
    rf.save(rf.build(tmp_path, next_session=_next), tmp_path)
    old = (tmp_path / stale).read_bytes()
    changed = ROWS[1].replace(",2,", f",{cell},")
    extra = ["NA,DDD,N,A,EQ,1,100,100,100,100,100,100,"] if cell == "3" else []
    _file(folder, "081226", [ROWS[0], changed, ROWS[2], *extra])
    rf.save(rf.build(tmp_path, next_session=_next), tmp_path)
    rf.load(tmp_path)
    (tmp_path / stale).write_bytes(old)
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)


def test_load_rejects_old_format_and_unreadable_files(tmp_path: Path) -> None:
    flags = _flags(tmp_path)
    rf.save(flags, tmp_path)
    flags.snapshots.select("as_of", "valid_from", "source", "symbols").write_parquet(
        tmp_path / rf.SNAPSHOTS_FILE
    )
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)
    (tmp_path / rf.SNAPSHOTS_FILE).write_bytes(b"not parquet")
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)


def test_interrupted_save_keeps_the_old_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flags = _flags(tmp_path)
    rf.save(flags, tmp_path)
    replaced: list[str] = []

    def crash(source: Path, target: Path) -> None:
        replaced.append(Path(target).name)
        raise OSError("disk full")

    monkeypatch.setattr(rf.os, "replace", crash)
    with pytest.raises(OSError, match="disk full"):
        rf.save(flags, tmp_path)
    assert replaced == [rf.ROWS_FILE.name]  # rows first, snapshots last
    monkeypatch.undo()
    assert rf.load(tmp_path).snapshots.equals(flags.snapshots)


# ---- more than one file for a day -----------------------------------------------------------

D8, D9, D10 = date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)
CLEAR_A, FLAGGED_A = ROWS[0], ROWS[0].replace(",EQ,100,", ",EQ,3,")
REVISED = ["081226 (1)", "081226-0a1b2c3d", "081226 (2)-0a1b2c3d"]


def _held(tmp_path: Path, files: dict[str, date | None]) -> None:
    record = {}
    for key, day in files.items():
        name = f"REG_IND{key}.csv"
        digest = hashlib.sha256((tmp_path / rf.REG_IND_DIR / name).read_bytes()).hexdigest()
        record[name] = {"day": day.isoformat() if day else None, "sha256": digest}
    (tmp_path / rf.REG_IND_DIR / rf.FIRST_HELD).write_text(
        json.dumps({"nightly_since": None, "files": record}), encoding="utf-8"
    )


@pytest.mark.leakage
@pytest.mark.parametrize("name", REVISED)
def test_a_revised_file_counts_from_the_session_after_it_arrived(tmp_path: Path, name: str) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    _file(folder, "081226", [CLEAR_A])
    _file(folder, name, [FLAGGED_A])
    ask = {"names": {"gsm_stage"}, "universe": {"AAA"}, **CAL}
    _held(tmp_path, {"081226": None, name: D8})  # the revision came the same evening
    rf.save(rf.build(tmp_path, next_session=_next), tmp_path)
    assert rf.flagged_symbols(rf.load(tmp_path), D9, **ask) == {"AAA"}
    _held(tmp_path, {"081226": None, name: D9})  # a day later: the 9th could not know
    rf.save(rf.build(tmp_path, next_session=_next), tmp_path)
    assert rf.flagged_symbols(rf.load(tmp_path), D9, **ask) == set()


def test_a_flag_in_any_version_of_the_day_counts_until_the_next_day(tmp_path: Path) -> None:
    """The original flags it and the revision does not: still flagged, not cleared early."""
    folder = tmp_path / rf.REG_IND_DIR
    _file(folder, "081226", [FLAGGED_A, ROWS[1]])
    _file(folder, "081226 (1)", [CLEAR_A, ROWS[1], ROWS[2]])
    _file(folder, "091226", [CLEAR_A])
    _held(tmp_path, {"081226": D8, "081226 (1)": D8, "091226": D9})
    flags = rf.build(tmp_path, next_session=_next)
    ask = {"names": {"gsm_stage"}, **CAL}
    assert rf.flagged_symbols(flags, D9, universe={"AAA", "BBB"}, **ask) == {"AAA", "BBB"}
    # CCC is in the revision only. Not flagged there is not proof of clear; flagged there counts.
    with pytest.raises(rf.UnknownSymbols) as caught:
        rf.flagged_symbols(flags, D9, universe={"AAA", "BBB", "CCC"}, **ask)
    assert caught.value.symbols == {"CCC"}
    irp = {"names": {"irp"}, "universe": {"AAA", "CCC"}, **CAL}
    assert rf.flagged_symbols(flags, D9, **irp) == {"CCC"}
    assert rf.flagged_symbols(flags, D10, universe={"AAA"}, **ask) == set()
    listed = rf.flags_at(flags, D9, **CAL)
    assert listed.select("symbol", "flag", "value").is_duplicated().sum() == 0
    assert set(listed["symbol"]) == {"AAA", "BBB", "CCC"}


@pytest.mark.parametrize("cut", ["081226", "081226 (1)"], ids=["original_cut", "revision_cut"])
def test_a_stock_missing_from_one_version_is_unknown_not_clear(tmp_path: Path, cut: str) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    for name in ("081226", "081226 (1)"):
        _file(folder, name, [ROWS[1]] if name == cut else [CLEAR_A, ROWS[1]])
    _held(tmp_path, {"081226": D8, "081226 (1)": D8})
    flags = rf.build(tmp_path, next_session=_next)
    ask = {"names": {"gsm_stage"}, **CAL}
    with pytest.raises(rf.UnknownSymbols) as caught:
        rf.flagged_symbols(flags, D9, universe={"AAA", "BBB"}, **ask)
    assert caught.value.symbols == {"AAA"}
    assert rf.flagged_symbols(flags, D9, universe={"BBB"}, **ask) == {"BBB"}


@pytest.mark.parametrize("name", ["081226", "081226 (1)"], ids=["only_file", "revision"])
def test_a_hand_saved_file_with_too_few_securities_is_not_used(tmp_path: Path, name: str) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    _file(folder, "081226", [CLEAR_A])
    path = _file(folder, name, [CLEAR_A])  # AAA and MIN_SECURITIES others
    _held(tmp_path, {"081226": D8, name: D8})
    rf.build(tmp_path, next_session=_next)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[: rf.MIN_SECURITIES]) + "\n", encoding="utf-8")  # one short
    _held(tmp_path, {"081226": D8, name: D8})
    with pytest.raises(rf.RiskFlagError, match="only 2999 securities"):
        rf.build(tmp_path, next_session=_next)


def test_a_flag_name_must_be_in_every_version_of_the_day(tmp_path: Path) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    _file(folder, "081226 (1)", [ROWS[0]])
    columns = [*COLUMNS, "New Measure"]
    _raw(folder, columns, [[*_row(COLUMNS), "100"]])
    _held(tmp_path, {"081226": D8, "081226 (1)": D8})
    flags = rf.build(tmp_path, next_session=_next)
    with pytest.raises(rf.UnknownFlags):
        rf.flagged_symbols(flags, D9, {"new_measure"}, universe={"AAA"}, **CAL)


def test_two_files_for_a_day_without_a_record_of_arrival_raise(tmp_path: Path) -> None:
    folder = tmp_path / rf.REG_IND_DIR
    _file(folder, "081226", [CLEAR_A])
    _file(folder, "081226 (1)", [FLAGGED_A])
    with pytest.raises(rf.RiskFlagError, match="two REG_IND files for the same day"):
        rf.build(tmp_path, next_session=_next)
    nse_files.note_first_held(tmp_path, D10)  # what `qp data flags` and the daily run do first
    snaps = rf.build(tmp_path, next_session=_next).snapshots
    assert dict(zip(snaps["source"], snaps["valid_from"], strict=True)) == {
        "REG_IND081226.csv": D9,
        "REG_IND081226 (1).csv": date(2026, 12, 11),
    }


@pytest.mark.parametrize(
    "name",
    [
        "REG_IND081226_revised.csv",
        "REG_IND081226 - Copy.csv",
        "Copy of REG_IND081226.csv",
        "reg_ind_081226.csv",
        "REG_IND081226.csv.zip",
        "REG_IND08122026.csv",
        "REG-IND081226.csv",
        "reg ind 081226.csv",
        "REGIND081226 (1).csv",
    ],
)
def test_an_unrecognised_reg_ind_file_raises(tmp_path: Path, name: str) -> None:
    _flags(tmp_path)
    (tmp_path / rf.REG_IND_DIR / name).write_text("x", encoding="utf-8")
    with pytest.raises(rf.RiskFlagError, match="not recognised"):
        rf.build(tmp_path, next_session=_next)


def test_an_unfinished_copy_is_not_a_file_yet(tmp_path: Path) -> None:
    _flags(tmp_path)
    (tmp_path / rf.REG_IND_DIR / "REG_IND101226.csv.part").write_text("x", encoding="utf-8")
    assert rf.build(tmp_path, next_session=_next).snapshots.height == 2


def test_a_header_only_file_is_not_a_snapshot(tmp_path: Path) -> None:
    path = _file(tmp_path, "081226", [])
    with pytest.raises(rf.RiskFlagError, match="no securities"):
        rf.parse_reg_ind(path, next_session=_next)


def test_a_calendar_that_cannot_answer_is_flags_unavailable(tmp_path: Path) -> None:
    def cannot(day: date) -> date:
        raise CalendarError(f"no NSE holiday list for {day.year}")

    flags = _flags(tmp_path)
    for calendar in ({**CAL, "next_session": cannot}, {**CAL, "previous_session": cannot}):
        with pytest.raises(rf.FlagsUnavailable, match="holiday list"):
            rf.flags_at(flags, D9, **calendar)
        with pytest.raises(rf.FlagsUnavailable, match="holiday list"):
            rf.flagged_symbols(flags, D9, {"gsm_stage"}, universe={"AAA"}, **calendar)
    with pytest.raises(rf.FlagsUnavailable, match="holiday list"):
        rf.build(tmp_path, next_session=cannot)


def test_cli_rejects_a_bad_asof_before_saving_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _file(tmp_path / rf.REG_IND_DIR, "081226", ROWS)
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["data", "flags", "--asof", "09-12-2026"])
    assert result.exit_code == 1
    assert "YYYY-MM-DD" in result.output
    assert isinstance(result.exception, SystemExit)
    assert not (tmp_path / rf.SNAPSHOTS_FILE).exists()


# ---- a file known to be bad leaves the flags unknown ----------------------------------------

D11 = date(2026, 12, 11)


def _ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), IST)


def _rebuild(tmp_path: Path, now: datetime) -> None:
    nse_files.rebuild(tmp_path, next_session=_next, now=now)


def _ask(tmp_path: Path, asof: date) -> set[str]:
    return rf.flagged_symbols(rf.load(tmp_path), asof, {"gsm_stage"}, universe={"AAA"}, **CAL)


def _bad(tmp_path: Path, name: str = "081226 (1)") -> Path:
    path = tmp_path / rf.REG_IND_DIR / f"REG_IND{name}.csv"
    path.write_text("Symbol\nAAA\n", encoding="utf-8")
    return path


def _good_day(tmp_path: Path) -> None:
    _file(tmp_path / rf.REG_IND_DIR, "081226", [CLEAR_A])
    _rebuild(tmp_path, _ist(D8, 19, 30))
    assert _ask(tmp_path, D9) == set()


@pytest.mark.parametrize("seen", [_ist(D8, 20), _ist(D9, 8)], ids=["evening", "before_open"])
def test_a_bad_newer_file_stops_the_old_flags_reading_clear(tmp_path: Path, seen: datetime) -> None:
    _good_day(tmp_path)
    _bad(tmp_path)
    with pytest.raises(rf.RiskFlagError):
        _rebuild(tmp_path, seen)
    with pytest.raises(rf.FlagsUnavailable, match="known to be bad"):
        _ask(tmp_path, D9)
    with pytest.raises(rf.FlagsUnavailable, match="known to be bad"):
        rf.flags_at(rf.load(tmp_path), D9, **CAL)


@pytest.mark.leakage
def test_an_error_seen_after_the_open_changes_nothing_known_at_that_open(tmp_path: Path) -> None:
    _good_day(tmp_path)
    _bad(tmp_path)
    with pytest.raises(rf.RiskFlagError):
        _rebuild(tmp_path, _ist(D9, 19, 30))
    assert _ask(tmp_path, D9) == set()  # nobody knew at the open of the 9th
    with pytest.raises(rf.FlagsUnavailable):
        _ask(tmp_path, D10)


@pytest.mark.leakage
def test_fixing_the_file_does_not_rewrite_the_days_it_was_bad(tmp_path: Path) -> None:
    _good_day(tmp_path)
    bad = _bad(tmp_path)
    for seen in (_ist(D8, 20), _ist(D9, 7)):  # still bad: the first sighting is the one kept
        with pytest.raises(rf.RiskFlagError):
            _rebuild(tmp_path, seen)
    bad.unlink()
    _file(tmp_path / rf.REG_IND_DIR, "081226 (1)", [FLAGGED_A])
    _rebuild(tmp_path, _ist(D9, 8))  # fixed before the open, but usable only from the 10th
    with pytest.raises(rf.FlagsUnavailable):
        _ask(tmp_path, D9)
    _file(tmp_path / rf.REG_IND_DIR, "091226", [FLAGGED_A])
    _rebuild(tmp_path, _ist(D9, 19))
    assert _ask(tmp_path, D10) == {"AAA"}
    _file(tmp_path / rf.REG_IND_DIR, "101226", [CLEAR_A])
    _rebuild(tmp_path, _ist(D10, 19))
    assert _ask(tmp_path, D11) == set()
    with pytest.raises(rf.FlagsUnavailable):  # still unknown, as it was at the time
        _ask(tmp_path, D9)


def test_an_unreadable_record_of_bad_files_is_unknown_not_clear(tmp_path: Path) -> None:
    _good_day(tmp_path)
    (tmp_path / rf.REG_IND_DIR / rf.BAD_WINDOWS).write_text("{", encoding="utf-8")
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)
    with pytest.raises(rf.RiskFlagError, match=rf.BAD_WINDOWS):
        _rebuild(tmp_path, _ist(D9, 19))
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)


def test_if_the_bad_window_cannot_be_recorded_the_old_flags_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _good_day(tmp_path)
    _bad(tmp_path)

    def full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(rf, "write_json", full)
    with pytest.raises((rf.RiskFlagError, OSError)):
        _rebuild(tmp_path, _ist(D8, 20))
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)


def test_cli_flags_failure_leaves_the_flags_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _file(tmp_path / rf.REG_IND_DIR, "081226", [CLEAR_A])
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    assert CliRunner().invoke(app, ["data", "flags"]).exit_code == 0
    _bad(tmp_path, "091226")
    assert CliRunner().invoke(app, ["data", "flags"]).exit_code == 1
    (window,) = rf.read_bad_windows(tmp_path)
    assert window.until is None


@pytest.mark.parametrize(
    "name", ["RE_GIND081226.csv", "081226.csv", "REGIN081226.CSV", "notes.csv"]
)
def test_any_other_csv_in_the_folder_raises(tmp_path: Path, name: str) -> None:
    _flags(tmp_path)
    (tmp_path / rf.REG_IND_DIR / name).write_text("x", encoding="utf-8")
    with pytest.raises(rf.RiskFlagError, match="not recognised"):
        rf.build(tmp_path, next_session=_next)


def test_files_that_are_not_csv_are_left_alone(tmp_path: Path) -> None:
    _flags(tmp_path)
    for name in ("desktop.ini", rf.MISSES, "081226.csv.part"):
        (tmp_path / rf.REG_IND_DIR / name).write_text("{}", encoding="utf-8")
    assert rf.build(tmp_path, next_session=_next).snapshots.height == 2


def test_the_documented_recovery_of_a_lost_record_keeps_the_days_unknown(tmp_path: Path) -> None:
    _good_day(tmp_path)
    record = tmp_path / rf.REG_IND_DIR / rf.BAD_WINDOWS
    record.write_text("{", encoding="utf-8")
    with pytest.raises(rf.RiskFlagError):
        _rebuild(tmp_path, _ist(D8, 20))
    record.write_text(
        '[{"since": "2026-12-01T00:00:00+05:30", "until": null, "error": "record lost"}]',
        encoding="utf-8",
    )
    _rebuild(tmp_path, _ist(D8, 21))
    assert _ask(tmp_path, D9) == set()  # from the session after the fix
    with pytest.raises(rf.FlagsUnavailable):
        _ask(tmp_path, D8)


@pytest.mark.parametrize("content", ["{}", '""', "", "null", '{"since": 1}'])
def test_a_record_of_bad_files_that_is_not_a_list_is_unreadable(
    tmp_path: Path, content: str
) -> None:
    """An empty object or string would otherwise read as "no file was ever bad"."""
    _good_day(tmp_path)
    (tmp_path / rf.REG_IND_DIR / rf.BAD_WINDOWS).write_text(content, encoding="utf-8")
    with pytest.raises(rf.RiskFlagError, match="unreadable"):
        rf.read_bad_windows(tmp_path)
    with pytest.raises(rf.FlagsUnavailable):
        rf.load(tmp_path)
