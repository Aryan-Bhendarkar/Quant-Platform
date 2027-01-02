"""The advisor's picks, scored on live prices (proposal 2026-12-30)."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pytest

from pipelines import advisor, advisor_score
from pipelines.news import news_job
from qp.data import corporate_actions
from qp.data.calendar import IST
from qp.data.store import SCHEMA
from qp.llm import claude
from qp.validation.holdout import HoldoutError

DAYS = [date(2026, 12, 14) + timedelta(days=i) for i in range(4)]  # Mon..Thu


def store(data: Path, paths: dict[str, list[float]], series: str = "EQ") -> None:
    """A price store with one flat bar a day: open = close."""
    rows = [(s, d, p) for s, path in paths.items() for d, p in zip(DAYS, path, strict=True)]
    frame = pl.DataFrame({n: pl.Series(n, [None] * len(rows), t) for n, t in SCHEMA.items()})
    frame = frame.with_columns(
        pl.Series("date", [d for _, d, _ in rows], pl.Date),
        pl.Series("symbol", [s for s, _, _ in rows], pl.String),
        pl.lit(series).alias("series"),
        *(pl.Series(n, [p for *_, p in rows], pl.Float64).alias(n) for n in
          ("open", "high", "low", "close")),
        pl.lit(1000, SCHEMA["volume"]).alias("volume"),
    )  # fmt: skip
    target = data / "prices_daily" / "year=2026" / "prices.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():  # a second series goes in the same file
        frame = pl.concat([pl.read_parquet(target), frame])
    frame.write_parquet(target)


def _dated(file: Path, day: date) -> None:
    stamp = datetime(day.year, day.month, day.day, 20, tzinfo=IST).timestamp()
    os.utime(file, (stamp, stamp))


def actions(
    data: Path,
    *splits: tuple[str, date, float],
    built: date = DAYS[-1],
    demerger: str = "",
    downloaded: date | None = DAYS[-1],
    until: date = date(2026, 12, 31),
    suffix: str = "",
) -> None:
    name = f"CF-CA-equities-01-01-2026-to-{until:%d-%m-%Y}{suffix}.csv"
    rows = [
        {
            **dict.fromkeys(corporate_actions.ACTION_SCHEMA),
            "symbol": s, "series": "EQ", "kind": "split", "ex_date": d, "factor": f,
            "status": corporate_actions.APPLIED, "as_of": d,
        }
        for s, d, f in splits
    ]  # fmt: skip
    if demerger:
        rows.append(
            {
                **dict.fromkeys(corporate_actions.ACTION_SCHEMA),
                "symbol": demerger, "series": "EQ", "kind": corporate_actions.DEMERGER,
                "ex_date": DAYS[2], "status": corporate_actions.LISTED, "as_of": DAYS[0],
            }
        )  # fmt: skip
    # the table names the file each row came from; a year's file always has rows of other stocks
    rows.append(
        {
            **dict.fromkeys(corporate_actions.ACTION_SCHEMA),
            "symbol": "ZZZ", "series": "EQ", "kind": "dividend", "ex_date": DAYS[0],
            "amount": 1.0, "status": corporate_actions.APPLIED, "as_of": DAYS[0],
        }
    )  # fmt: skip
    rows = [{**row, "source": name} for row in rows]
    frame = pl.DataFrame(rows, schema=corporate_actions.ACTION_SCHEMA)
    file = corporate_actions.write_actions(frame, data)
    _dated(file, built)
    if downloaded is not None:  # the NSE file the table was built from
        folder = data.joinpath(*corporate_actions.RAW_FOLDER)
        folder.mkdir(parents=True, exist_ok=True)
        raw = folder / name
        raw.write_text("SYMBOL\n", encoding="utf-8")
        _dated(raw, downloaded)


def picked(data: Path, day: date = DAYS[0], **pick: Any) -> None:
    made = {"symbol": "AAA", "stance": "buy", "horizon_sessions": 2, "confidence": 0.5, **pick}
    body = {"date": day.isoformat(), "symbols": ["AAA", "BBB", "CCC"], "picks": [made]}
    folder = advisor.folder(data)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.json").write_text(json.dumps(body), encoding="utf-8")


def scores(data: Path) -> list[dict[str, Any]]:
    return pl.read_csv(advisor.folder(data) / "scores.csv").to_dicts()


WAITING = "1 awaiting a newer NSE corporate-actions file, then `qp data actions`"
FLAT = {"BBB": [10.0] * 4, "CCC": [10.0] * 4}


def test_picks_are_scored_with_splits_adjusted(tmp_path: Path) -> None:
    """2-for-1 on the last day of the window: 100 to 55 is a 10% rise."""
    store(tmp_path, {"AAA": [90.0, 100.0, 55.0, 55.0], **FLAT})
    actions(tmp_path, ("AAA", DAYS[2], 0.5))
    picked(tmp_path)
    assert advisor_score.run(tmp_path) == "1 pick(s) scored"
    (row,) = scores(tmp_path)
    assert row["pick_return"] == pytest.approx(0.10)
    assert row["score"] == pytest.approx(0.10 - advisor.ROUND_TRIP_COST)


def test_no_picks_reads_nothing(tmp_path: Path) -> None:
    assert advisor_score.run(tmp_path) == "no picks yet"
    assert not (tmp_path / "reports").exists()


def test_an_unreadable_report_is_named_not_fatal(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [10.0] * 4, **FLAT})
    actions(tmp_path)
    picked(tmp_path)
    (advisor.folder(tmp_path) / "2026-12-13.json").write_text("{", encoding="utf-8")
    assert advisor_score.run(tmp_path) == "1 pick(s) scored; 1 unreadable report(s)"


def test_missing_actions_stop_the_scoring(tmp_path: Path) -> None:
    """Without them a split would be scored as a fall."""
    store(tmp_path, {"AAA": [10.0] * 4, **FLAT})
    picked(tmp_path)
    with pytest.raises(corporate_actions.ActionsError):
        advisor_score.run(tmp_path)
    assert not (advisor.folder(tmp_path) / "scores.csv").exists()


def statuses(data: Path) -> list[str]:
    return [row["status"] for row in scores(data)]


def test_a_demerger_is_not_scored_as_a_fall(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, demerger="AAA")
    picked(tmp_path)
    advisor_score.run(tmp_path)
    assert statuses(tmp_path) == ["corporate_action"]
    assert scores(tmp_path)[0]["score"] is None


def test_a_window_newer_than_the_actions_table_is_not_scored(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, built=DAYS[1])
    picked(tmp_path)
    assert advisor_score.run(tmp_path) == f"0 pick(s) scored; {WAITING}"
    assert statuses(tmp_path) == ["actions_out_of_date"]


def test_an_actions_table_of_an_older_format_stops_the_scoring(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [10.0] * 4, **FLAT})
    (tmp_path / "reference").mkdir()
    pl.DataFrame(schema=corporate_actions.ACTION_SCHEMA).write_parquet(
        tmp_path / "reference" / corporate_actions.TABLE_NAME
    )
    picked(tmp_path)
    with pytest.raises(corporate_actions.ActionsError):
        advisor_score.run(tmp_path)


def test_other_series_are_not_mixed_in(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 110.0, 110.0], **FLAT})
    store(tmp_path, {"AAA": [1.0, 1.0, 1.0, 1.0]}, series="BL")
    actions(tmp_path)
    picked(tmp_path)
    advisor_score.run(tmp_path)
    assert scores(tmp_path)[0]["pick_return"] == pytest.approx(0.10)


@pytest.mark.parametrize(
    "body",
    [
        {"picks": None},
        {"symbols": None},
        {"symbols": [1, 2]},
        {"picks": [{"symbol": "AAA", "stance": "buy", "confidence": 0.5}]},
        {"picks": [{"symbol": "AAA", "stance": "buy", "horizon_sessions": 0, "confidence": 1}]},
    ],
)
def test_a_badly_shaped_report_is_named_not_fatal(tmp_path: Path, body: dict[str, Any]) -> None:
    store(tmp_path, {"AAA": [10.0] * 4, **FLAT})
    actions(tmp_path)
    picked(tmp_path)
    good = {"date": "2026-12-13", "symbols": ["AAA"], "picks": []}
    path = advisor.folder(tmp_path) / "2026-12-13.json"
    path.write_text(json.dumps(good | body), encoding="utf-8")
    assert advisor_score.run(tmp_path) == "1 pick(s) scored; 1 unreadable report(s)"


def test_a_zero_price_is_a_missing_price(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 0.0, 100.0, 100.0], **FLAT})
    actions(tmp_path)
    picked(tmp_path)
    advisor_score.run(tmp_path)
    assert statuses(tmp_path) == ["missing_price"]


@pytest.mark.leakage
@pytest.mark.parametrize(
    "source",
    [
        "from pipelines import advisor_score\nadvisor_score.run(data)",
        "from pipelines.news import news_job\n"
        "news_job(data, latest=None, symbols=None, advise=True)",
    ],
)
def test_research_code_cannot_have_the_picks_scored(tmp_path: Path, source: str) -> None:
    code = compile(source, str(tmp_path / "research" / "look.py"), "exec")
    with pytest.raises(HoldoutError):
        exec(code, {"data": tmp_path})  # noqa: S102


def test_the_news_job_scores_the_picks_and_records_only_a_count(tmp_path: Path) -> None:
    def no_model(*_: Any, **__: Any) -> Any:
        raise claude.ClaudeError("off")

    class NoFilings:
        def get_json(self, url: str) -> list[dict[str, Any]]:
            return []

    store(tmp_path, {"AAA": [90.0, 100.0, 110.0, 110.0], **FLAT})
    actions(tmp_path)
    picked(tmp_path)
    news_job(
        tmp_path,
        latest=lambda: DAYS[-1],
        symbols=lambda _: ["AAA", "BBB", "CCC"],
        transport=NoFilings,
        now=lambda: datetime(2026, 12, 18, 7, 30, tzinfo=IST),
        runner=no_model,
        feed_get=lambda _: b'<?xml version="1.0"?><rss version="2.0"><channel/></rss>',
        advise=True,
    )()
    assert statuses(tmp_path) == ["scored"]
    with duckdb.connect(str(tmp_path / "state.duckdb"), read_only=True) as con:
        rows = [str(row) for row in con.execute("select * from news_runs").fetchall()]
    (line,) = [row for row in rows if "advisor_score" in row]
    assert "advisor_score: 1 pick(s) scored" in line


@pytest.mark.parametrize(
    "files",
    [
        {"downloaded": DAYS[1]},  # an old file, however newly the table was built from it
        {"until": DAYS[1]},  # a file that stops before the window does
        {"downloaded": None},  # no file at all
    ],
)
def test_coverage_is_the_download_not_the_rebuild(tmp_path: Path, files: dict[str, Any]) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, built=date(2027, 1, 20), **files)
    picked(tmp_path)
    assert advisor_score.run(tmp_path) == f"0 pick(s) scored; {WAITING}"
    assert statuses(tmp_path) == ["actions_out_of_date"]


def waits(data: Path) -> None:
    picked(data)
    assert advisor_score.run(data) == f"0 pick(s) scored; {WAITING}"
    assert statuses(data) == ["actions_out_of_date"]


def test_a_second_copy_of_a_file_keeps_the_end_date_in_its_name(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, built=date(2027, 1, 20), until=DAYS[1], suffix="-0a1b2c3d")
    waits(tmp_path)


def test_the_download_day_is_the_recorded_one_not_the_filing_day(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path)  # the filed copy is dated DAYS[-1]
    name = "CF-CA-equities-01-01-2026-to-31-12-2026.csv"
    (tmp_path / "raw" / "manifest_manual.csv").write_text(
        "path,original_name,bytes,sha256,source,retrieved_at\n"
        f"raw/corporate_actions/equity/{name},{name},1,x,nse,{DAYS[1]}T12:00:00+00:00\n",
        encoding="utf-8",
    )
    waits(tmp_path)


def test_a_file_the_table_was_not_built_from_covers_nothing(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, built=DAYS[-1], downloaded=DAYS[1])
    newer = tmp_path.joinpath(*corporate_actions.RAW_FOLDER)
    newer /= "CF-CA-equities-01-01-2027-to-31-12-2027.csv"
    newer.write_text("SYMBOL\n", encoding="utf-8")
    _dated(newer, DAYS[-1])
    waits(tmp_path)


def also_filed(data: Path, name: str, downloaded: date, built: date) -> None:
    """A second NSE file the table was built from."""
    table = data / "reference" / corporate_actions.TABLE_NAME
    frame = pl.read_parquet(table)
    extra = frame.tail(1).with_columns(source=pl.lit(name), ex_date=pl.lit(DAYS[1]))
    corporate_actions.write_actions(pl.concat([frame, extra]), data)
    _dated(table, built)
    raw = data.joinpath(*corporate_actions.RAW_FOLDER) / name
    raw.write_text("SYMBOL\n", encoding="utf-8")
    _dated(raw, downloaded)


def test_a_gap_between_two_files_ends_the_coverage(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path, downloaded=DAYS[1])  # 2026, fetched before the window ends
    later = "CF-CA-equities-01-01-2027-to-31-12-2027.csv"
    also_filed(tmp_path, later, date(2027, 1, 19), date(2027, 1, 20))
    waits(tmp_path)


def test_a_file_newer_than_the_table_covers_nothing(tmp_path: Path) -> None:
    store(tmp_path, {"AAA": [90.0, 100.0, 75.0, 75.0], **FLAT})
    actions(tmp_path)
    folder = tmp_path.joinpath(*corporate_actions.RAW_FOLDER)
    _dated(folder / "CF-CA-equities-01-01-2026-to-31-12-2026.csv", date(2027, 1, 21))
    waits(tmp_path)
