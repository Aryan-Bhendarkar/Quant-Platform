"""Verification against official files and NSE MCP (P0-13). Every price here is made up."""

import json
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

from qp import cli
from qp.data import verify
from qp.data.bhavcopy import SCHEMA
from qp.data.nse_mcp import NseMcp
from qp.data.store import read_prices, scan_prices, write_year
from test_nse_mcp import Transport, envelope
from test_prices import OLD_HEADER, write

NOW = datetime(2030, 1, 20, 6, 0, tzinfo=UTC)
PERIODS = [(date(2008, 1, 1), date(2009, 3, 31)), (date(2022, 1, 1), date(2022, 12, 31))]


def rows(day: date, symbols: dict[str, float], source: str, series: str = "EQ") -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": [day] * len(symbols),
            "symbol": list(symbols),
            "series": [series] * len(symbols),
            "isin": [None] * len(symbols),
            "open": [p for p in symbols.values()],
            "high": [p + 1 for p in symbols.values()],
            "low": [p - 1 for p in symbols.values()],
            "close": [p for p in symbols.values()],
            "last": [p for p in symbols.values()],
            "prev_close": [p for p in symbols.values()],
            "volume": [100] * len(symbols),
            "turnover": [p * 100 for p in symbols.values()],
            "trades": [5] * len(symbols),
            "as_of": [datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=11)]
            * len(symbols),
            "source": [source] * len(symbols),
        },
        schema=SCHEMA,
    )


def store_days(
    data_dir: Path, days: list[date], symbols: dict[str, float], source: str = "tejhq"
) -> None:
    for year in sorted({d.year for d in days}):
        frame = pl.concat([rows(d, symbols, source) for d in days if d.year == year])
        write_year(data_dir, year, frame)


def weekdays(year: int, count: int = 30, month: int = 1) -> list[date]:
    out, day = [], date(year, month, 1)
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def official_file(folder: Path, day: date, symbols: dict[str, float]) -> Path:
    """An old-layout bhavcopy (before 2024-07-08)."""
    lines = [
        f"{s},EQ,{p},{p + 1},{p - 1},{p},{p},{p},100,{p * 100},{day:%d}-{day:%b}-{day:%Y}".upper()
        + ","
        for s, p in symbols.items()
    ]
    name = f"cm{day.strftime('%d%b%Y').upper()}bhav.csv"
    folder.mkdir(parents=True, exist_ok=True)
    return write(folder / name, OLD_HEADER, *lines)


# --- plan --------------------------------------------------------------------------------------


@pytest.fixture
def history(tmp_path: Path) -> Path:
    days = [d for year in range(2005, 2013) for d in weekdays(year) + weekdays(year, 5, 7)]
    days += weekdays(2022) + weekdays(2022, 5, 7)
    store_days(tmp_path, days, {"AAA": 10.0})
    last = [d for d in days if d.year == 2008][-1]
    write_year(
        tmp_path,
        2008,
        pl.concat(
            [
                read_prices(tmp_path).filter(pl.col("date").dt.year() == 2008),
                rows(last, {"HDFC": 5.0}, "tejhq"),
            ]
        ),
    )
    return tmp_path


def plan(data_dir: Path, seed: int = verify.SEED) -> list[verify.PlannedDate]:
    return verify.build_plan(
        scan_prices(data_dir),
        pl.DataFrame(schema={"symbol": pl.String, "kind": pl.String, "date": pl.Date}),
        seed=seed,
        periods=PERIODS,
        delisted=("HDFC",),
    )


def test_plan_is_reproducible_and_seed_dependent(history: Path) -> None:
    assert plan(history) == plan(history)
    assert [p.day for p in plan(history)] != [p.day for p in plan(history, seed=1)]


def test_plan_covers_every_year_and_each_must_include_period(history: Path) -> None:
    days = [p.day for p in plan(history)]
    assert {d.year for d in days} == {*range(2005, 2013), 2022}
    for start, end in PERIODS:
        assert sum(start <= d <= end for d in days) >= verify.MIN_PER_PERIOD


def test_plan_has_the_delisted_last_session_and_only_stored_sessions(history: Path) -> None:
    stored = set(read_prices(history)["date"].to_list())
    planned = plan(history)
    assert all(p.day in stored for p in planned)
    hdfc = [p for p in planned if "last stored session of HDFC" in p.reasons]
    assert [p.day for p in hdfc] == [
        read_prices(history).filter(pl.col("symbol") == "HDFC")["date"].max()
    ]


def test_plan_skips_sessions_already_held_from_an_official_file(history: Path) -> None:
    held = weekdays(2005)[4]
    stored = read_prices(history).filter(pl.col("date").dt.year() == 2005)
    official = stored.with_columns(
        pl.when(pl.col("date") == held)
        .then(pl.lit("nse_manual"))
        .otherwise(pl.col("source"))
        .alias("source")
    )
    write_year(history, 2005, official)
    assert held not in [p.day for p in plan(history)]


def test_plan_uses_corporate_action_ex_dates(history: Path) -> None:
    day = weekdays(2010)[5]
    actions = pl.DataFrame(
        {"symbol": ["AAA"], "kind": ["split"], "date": [day]},
        schema={"symbol": pl.String, "kind": pl.String, "date": pl.Date},
    )
    planned = verify.build_plan(scan_prices(history), actions, periods=PERIODS, delisted=("HDFC",))
    assert any("split ex-date of AAA" in p.reasons for p in planned if p.day == day)


def test_file_names_follow_nse_naming() -> None:
    assert verify.file_name_for(date(2005, 1, 3)) == "cm03JAN2005bhav.csv.zip"
    assert verify.file_name_for(date(2024, 7, 5)) == "cm05JUL2024bhav.csv.zip"
    assert verify.file_name_for(date(2024, 7, 8)) == "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"


def test_plan_file_states_seed_and_source(history: Path, tmp_path: Path) -> None:
    target = tmp_path / "out" / "plan.md"
    verify.write_plan(plan(history), target, seed=verify.SEED, today=date(2030, 1, 20))
    text = target.read_text(encoding="utf-8")
    assert str(verify.SEED) in text
    assert "All Reports" in text
    assert "Archives" in text
    assert "cm03JAN2005bhav.csv.zip" in text or "bhav.csv.zip" in text


def test_real_validation_config_has_three_periods() -> None:
    assert len(verify.must_include_periods()) == 3


@pytest.mark.leakage
def test_plan_never_names_a_session_after_the_last_stored_one(history: Path) -> None:
    last = read_prices(history)["date"].max()
    assert all(p.day <= last for p in plan(history))


# --- official files ----------------------------------------------------------------------------


def test_matching_file_is_clean_and_counts_rows(history: Path, tmp_path: Path) -> None:
    day = weekdays(2010)[3]
    file = official_file(tmp_path / "dl", day, {"AAA": 10.0})
    [result] = verify.verify_files(scan_prices(history), [file])
    assert result["clean"] and result["matched"] == 1 and result["date"] == day
    assert result["sources"] == ["tejhq"]


def test_price_volume_and_missing_row_differences_are_counted(
    history: Path, tmp_path: Path
) -> None:
    day = weekdays(2010)[3]
    file = official_file(tmp_path / "dl", day, {"AAA": 10.02, "BBB": 5.0})
    [result] = verify.verify_files(scan_prices(history), [file])
    assert not result["clean"]
    assert (result["price_mismatches"], result["only_right"], result["only_left"]) == (1, 1, 0)


def test_tolerance_is_one_paisa(history: Path, tmp_path: Path) -> None:
    day = weekdays(2010)[3]
    file = official_file(tmp_path / "dl", day, {"AAA": 10.005})
    [result] = verify.verify_files(scan_prices(history), [file])
    assert result["clean"]


def test_unreadable_file_is_reported_not_raised(history: Path, tmp_path: Path) -> None:
    bad = tmp_path / "dl" / "cm04JAN2010bhav.csv.zip"
    bad.parent.mkdir()
    bad.write_bytes(b"not a zip")
    [result] = verify.verify_files(scan_prices(history), [bad])
    assert result["date"] is None and result["error"]


def test_zip_is_read(history: Path, tmp_path: Path) -> None:
    day = weekdays(2010)[3]
    csv = official_file(tmp_path / "raw", day, {"AAA": 10.0})
    archive = tmp_path / "dl" / (csv.name + ".zip")
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, "w") as z:
        z.write(csv, csv.name)
    [result] = verify.verify_files(scan_prices(history), [archive])
    assert result["clean"]


def test_third_party_year_needs_two_clean_official_dates(history: Path, tmp_path: Path) -> None:
    days = [weekdays(2010)[0], weekdays(2010, 5, 7)[0]]
    files = [official_file(tmp_path / "dl", d, {"AAA": 10.0}) for d in days]
    prices = scan_prices(history)
    one = verify.verified_flags(prices, verify.verify_files(prices, files[:1]), [])
    two = verify.verified_flags(prices, verify.verify_files(prices, files), [])
    assert not one["tejhq:2010"]["verified"] and "1 of 2" in one["tejhq:2010"]["reason"]
    assert two["tejhq:2010"]["verified"]
    assert not two["tejhq:2011"]["verified"]  # no files for 2011


def test_one_differing_file_unverifies_the_year(history: Path, tmp_path: Path) -> None:
    days = [weekdays(2010)[0], weekdays(2010)[1], weekdays(2010, 5, 7)[0]]
    prices_in = {days[0]: 10.0, days[1]: 10.0, days[2]: 11.0}
    files = [official_file(tmp_path / "dl", d, {"AAA": p}) for d, p in prices_in.items()]
    prices = scan_prices(history)
    flags = verify.verified_flags(prices, verify.verify_files(prices, files), [])
    assert not flags["tejhq:2010"]["verified"]
    assert flags["tejhq:2010"]["official_dates_differing"] == 1


def test_official_source_year_verified_only_when_every_session_is_covered(tmp_path: Path) -> None:
    days = [date(2005, 1, 3), date(2005, 1, 4)]
    store_days(tmp_path, days, {"AAA": 10.0}, source="nse_manual")
    prices = scan_prices(tmp_path)
    one = official_file(tmp_path / "dl", days[0], {"AAA": 10.0})
    assert not verify.verified_flags(prices, verify.verify_files(prices, [one]), [])[
        "nse_manual:2005"
    ]["verified"]
    both = [one, official_file(tmp_path / "dl", days[1], {"AAA": 10.0})]
    assert verify.verified_flags(prices, verify.verify_files(prices, both), [])["nse_manual:2005"][
        "verified"
    ]


def test_mcp_difference_vetoes_but_agreement_never_grants(history: Path, tmp_path: Path) -> None:
    prices = scan_prices(history)
    agree = [{"year": 2010, "error": None, "clean": True, "sources": ["tejhq"]} for _ in range(50)]
    assert not verify.verified_flags(prices, [], agree)["tejhq:2010"]["verified"]
    days = [weekdays(2010)[0], weekdays(2010, 5, 7)[0]]
    files = [official_file(tmp_path / "dl", d, {"AAA": 10.0}) for d in days]
    results = verify.verify_files(prices, files)
    veto = [{"year": 2010, "error": None, "clean": False, "sources": ["tejhq"]}]
    assert verify.verified_flags(prices, results, [])["tejhq:2010"]["verified"]
    assert not verify.verified_flags(prices, results, veto)["tejhq:2010"]["verified"]


def test_require_verified_refuses_unverified_years(tmp_path: Path) -> None:
    with pytest.raises(verify.UnverifiedError, match="no verification"):
        verify.require_verified(tmp_path, "tejhq", 2010)
    flags = {
        "tejhq:2010": {"verified": True, "reason": ""},
        "tejhq:2011": {"verified": False, "reason": "0 of 2 needed official dates compared"},
    }
    verify.write_flags(tmp_path, flags, NOW)
    verify.require_verified(tmp_path, "tejhq", 2010)
    with pytest.raises(verify.UnverifiedError, match="0 of 2"):
        verify.require_verified(tmp_path, "tejhq", 2011)
    with pytest.raises(verify.UnverifiedError, match="not stored"):
        verify.require_verified(tmp_path, "tejhq", 2012)


# --- NSE MCP -----------------------------------------------------------------------------------


def mcp_store(tmp_path: Path) -> None:
    days = [d for d in weekdays(2022, 200) if d < date(2022, 10, 1)]
    days += [d for d in weekdays(2023, 100)]
    store_days(tmp_path, days, {"AAA": 10.0, "BBB": 20.0})


def test_sample_is_seeded_complete_months_after_mcp_start(tmp_path: Path) -> None:
    mcp_store(tmp_path)
    prices = scan_prices(tmp_path)
    kwargs: dict[str, Any] = {"count": 6, "last_full_month": (2023, 3)}
    first = verify.sample_symbol_months(prices, seed=1, **kwargs)
    assert first == verify.sample_symbol_months(prices, seed=1, **kwargs)
    assert len(first) == 6
    assert {row[1] for row in first} == {2022, 2023}  # spread over the years
    assert all((row[1], row[2]) <= (2023, 3) and row[3].month == row[2] for row in first)


@pytest.mark.leakage
def test_sample_ignores_months_before_mcp_and_incomplete_months(tmp_path: Path) -> None:
    store_days(tmp_path, weekdays(2021, 260), {"AAA": 10.0})
    store_days(tmp_path, weekdays(2022, 25), {"AAA": 10.0})
    picked = verify.sample_symbol_months(
        scan_prices(tmp_path), seed=1, count=50, last_full_month=(2022, 1)
    )
    assert all((y, m) >= (2022, 1) for _s, y, m, _e in picked)
    assert all(e <= date(2022, 1, 31) for *_x, e in picked)


def history_payload(
    symbol: str, days: list[date], close: float, series: str = "EQ"
) -> dict[str, Any]:
    return {
        "data": [
            {
                "date": d.isoformat(),
                "symbol": symbol,
                "series": series,
                "open": close,
                "high": close + 1,
                "low": close - 1,
                "close": close,
                "prevClose": close,
                "volume": 100,
            }
            for d in days
        ]
    }


def fake_mcp(payloads: dict[str, dict[str, Any]]) -> tuple[NseMcp, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    class ByArgs(Transport):
        def __call__(self, url: str, body: dict[str, Any]) -> Any:
            seen.append(body["params"]["arguments"])
            return envelope(payloads[body["params"]["arguments"]["symbol"]])

    ticks = iter(float(n) for n in range(10_000))
    client = NseMcp(
        None,
        transport=ByArgs({}),
        clock=lambda: next(ticks),
        sleep=lambda _s: None,
        today=lambda: date(2030, 1, 20),
    )
    return client, seen


def test_mcp_comparison_counts_matches_and_differences(tmp_path: Path) -> None:
    mcp_store(tmp_path)
    prices = scan_prices(tmp_path)
    sample = verify.sample_symbol_months(prices, seed=1, count=2, last_full_month=(2023, 3))
    january = [d for d in weekdays(2022, 200) if d.month == 1]
    payloads: dict[str, dict[str, Any]] = {}
    for symbol, price in (("AAA", 10.0), ("BBB", 21.0)):  # BBB differs from the stored 20.0
        in_month = [
            d
            for d in [d for d in weekdays(2022, 200) + weekdays(2023, 100)]
            if any(d.year == y and d.month == m for _s, y, m, _e in sample)
        ]
        payloads[symbol] = history_payload(symbol, in_month or january, price)
    client, seen = fake_mcp(payloads)
    results = verify.verify_mcp(prices, client, sample)
    assert len(results) == 2 and client.requests == len(seen) == 2
    assert all(r["error"] is None for r in results)
    by_symbol = {r["symbol"]: r for r in results}
    assert by_symbol["BBB"]["price_mismatches"] > 0
    assert not by_symbol["BBB"]["clean"]
    assert all(call["months"] == 2 for call in seen)


def test_mcp_keeps_only_eq_rows(tmp_path: Path) -> None:
    mcp_store(tmp_path)
    prices = scan_prices(tmp_path)
    [(symbol, year, month, end)] = verify.sample_symbol_months(
        prices, seed=1, count=1, last_full_month=(2022, 3)
    )
    days = [d for d in weekdays(2022, 200) if d.month == month and d.year == year]
    payload = history_payload(symbol, days, 10.0 if symbol == "AAA" else 20.0)
    payload["data"] += history_payload(symbol, days, 99.0, series="BE")["data"]
    client, _ = fake_mcp({symbol: payload})
    [result] = verify.verify_mcp(prices, client, [(symbol, year, month, end)])
    assert result["clean"]


# --- delisted ----------------------------------------------------------------------------------


def test_delisted_check_reports_span_and_gaps(tmp_path: Path) -> None:
    days = weekdays(2010, 10)
    store_days(tmp_path, days, {"AAA": 10.0})
    gone = days[:4] + days[5:7]  # misses days[4] inside its span
    write_year(
        tmp_path,
        2010,
        pl.concat([read_prices(tmp_path), *(rows(d, {"OLDCO": 3.0}, "tejhq") for d in gone)]),
    )
    out = {r["symbol"]: r for r in verify.delisted_check(scan_prices(tmp_path), ("OLDCO", "NOPE"))}
    assert out["OLDCO"]["last"] == days[6]
    assert (out["OLDCO"]["sessions_in_span"], out["OLDCO"]["missing_sessions"]) == (7, 1)
    assert out["NOPE"]["stored"] is False


# --- command line ------------------------------------------------------------------------------


def test_verify_plan_command_writes_the_owner_list(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(history))
    target = tmp_path / "owner.md"
    monkeypatch.setattr(verify, "must_include_periods", lambda: PERIODS)
    result = CliRunner().invoke(cli.app, ["data", "verify-plan", "--out", str(target)])
    assert result.exit_code == 0, result.output
    assert "seed" in target.read_text(encoding="utf-8")
    assert json.loads((history / "checks" / "verification" / "plan.json").read_text())["seed"]


def test_verify_command_without_files_writes_unverified_flags(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_DATA_DIR", str(history))
    report = tmp_path / "report.md"
    result = CliRunner().invoke(cli.app, ["data", "verify", "--no-mcp", "--report", str(report)])
    assert result.exit_code == 0, result.output
    flags = json.loads(verify.flags_path(history).read_text())["flags"]
    assert flags and not any(f["verified"] for f in flags.values())
    assert "Verification report" in report.read_text(encoding="utf-8")


def test_thin_special_sessions_are_not_ordinary_sessions(tmp_path: Path) -> None:
    days = weekdays(2010, 10)
    symbols = {f"S{n}": 10.0 for n in range(10)}
    store_days(tmp_path, days, symbols)
    sunday = date(2010, 5, 16)  # only gold ETFs traded
    write_year(
        tmp_path,
        2010,
        pl.concat([read_prices(tmp_path), rows(sunday, {"GOLDBEES": 1800.0}, "tejhq")]),
    )
    assert sunday not in verify.full_sessions(scan_prices(tmp_path))
    assert set(days) <= set(verify.full_sessions(scan_prices(tmp_path)))


def test_mcp_gap_on_a_confirmed_special_session_does_not_veto(
    history: Path, tmp_path: Path
) -> None:
    prices = scan_prices(history)
    days = [weekdays(2010)[0], weekdays(2010, 5, 7)[0]]
    results = verify.verify_files(
        prices, [official_file(tmp_path / "dl", d, {"AAA": 10.0}) for d in days]
    )
    gap = {
        "year": 2010, "error": None, "clean": False, "sources": ["tejhq"], "price_mismatches": 0,
        "volume_mismatches": 0, "only_right": 0, "only_left": 1, "only_stored_dates": [days[0]],
    }  # fmt: skip
    assert verify.verified_flags(prices, results, [gap])["tejhq:2010"]["verified"]
    unconfirmed = {**gap, "only_stored_dates": [date(2010, 5, 16)]}
    assert not verify.verified_flags(prices, results, [unconfirmed])["tejhq:2010"]["verified"]


def test_plan_includes_special_weekend_sessions(tmp_path: Path) -> None:
    days = weekdays(2010, 20)
    store_days(tmp_path, [*days, date(2010, 3, 6)], {"AAA": 10.0})  # a Saturday
    planned = verify.build_plan(
        scan_prices(tmp_path),
        pl.DataFrame(schema={"symbol": pl.String, "kind": pl.String, "date": pl.Date}),
        periods=[],
        delisted=(),
    )
    assert date(2010, 3, 6) in [p.day for p in planned]


def test_two_official_dates_in_one_quarter_do_not_verify_a_year(
    history: Path, tmp_path: Path
) -> None:
    prices = scan_prices(history)
    files = [official_file(tmp_path / "dl", d, {"AAA": 10.0}) for d in weekdays(2010)[:2]]
    flag = verify.verified_flags(prices, verify.verify_files(prices, files), [])["tejhq:2010"]
    assert not flag["verified"] and "quarter" in flag["reason"]
    assert "sampled" in flag["basis"]


def test_official_file_without_eq_rows_is_not_clean(history: Path, tmp_path: Path) -> None:
    day = weekdays(2010)[3]
    folder = tmp_path / "dl"
    folder.mkdir()
    header = OLD_HEADER
    line = f"AAA,BE,10,11,9,10,10,10,100,1000,{day:%d}-{day:%b}-{day:%Y},".upper()
    file = write(folder / f"cm{day.strftime('%d%b%Y').upper()}bhav.csv", header, line)
    prices = scan_prices(history).filter(pl.col("series") == "BE")  # nothing stored in EQ
    [result] = verify.verify_files(prices, [file])
    assert not result["clean"]
