"""The advisor's picks, scored on live prices (proposal 2026-12-30)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from pipelines import advisor, advisor_score
from qp.data import corporate_actions
from qp.data.store import SCHEMA

DAYS = [date(2026, 12, 14) + timedelta(days=i) for i in range(4)]  # Mon..Thu


def store(data: Path, paths: dict[str, list[float]]) -> None:
    """A price store with one flat bar a day: open = close."""
    rows = [(s, d, p) for s, path in paths.items() for d, p in zip(DAYS, path, strict=True)]
    frame = pl.DataFrame({n: pl.Series(n, [None] * len(rows), t) for n, t in SCHEMA.items()})
    frame = frame.with_columns(
        pl.Series("date", [d for _, d, _ in rows], pl.Date),
        pl.Series("symbol", [s for s, _, _ in rows], pl.String),
        pl.lit("EQ").alias("series"),
        *(pl.Series(n, [p for *_, p in rows], pl.Float64).alias(n) for n in
          ("open", "high", "low", "close")),
        pl.lit(1000, SCHEMA["volume"]).alias("volume"),
    )  # fmt: skip
    target = data / "prices_daily" / "year=2026" / "prices.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(target)


def actions(data: Path, *splits: tuple[str, date, float]) -> None:
    rows = [
        {
            **dict.fromkeys(corporate_actions.ACTION_SCHEMA),
            "symbol": s, "series": "EQ", "kind": "split", "ex_date": d, "factor": f,
            "status": corporate_actions.APPLIED, "as_of": d,
        }
        for s, d, f in splits
    ]  # fmt: skip
    frame = pl.DataFrame(rows, schema=corporate_actions.ACTION_SCHEMA)
    corporate_actions.write_actions(frame, data)


def picked(data: Path, day: date = DAYS[0], **pick: Any) -> None:
    made = {"symbol": "AAA", "stance": "buy", "horizon_sessions": 2, "confidence": 0.5, **pick}
    body = {"date": day.isoformat(), "symbols": ["AAA", "BBB", "CCC"], "picks": [made]}
    folder = advisor.folder(data)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.json").write_text(json.dumps(body), encoding="utf-8")


def scores(data: Path) -> list[dict[str, Any]]:
    return pl.read_csv(advisor.folder(data) / "scores.csv").to_dicts()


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
