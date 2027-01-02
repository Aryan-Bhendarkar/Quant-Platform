"""Score the morning advisor's dated picks against what prices then did (proposal 2026-12-30).

The picks are recent, so this reads 2025-and-later prices: it is named in
`qp.validation.guard.OPERATIONAL`, and it refuses a caller that is not. It hands back a count only.
The returns go to `reports/advisor/scores.csv`, which is for the owner: research must not read it
(CLAUDE.md rule 5).

A window is left unscored, and says why, when a demerger falls in it or when it ends after the
last day the downloaded corporate-actions files cover: either would score as a loss what was not
one.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from pipelines import advisor
from qp.data import corporate_actions, inbox
from qp.data.calendar import IST
from qp.data.store import scan_prices
from qp.validation.guard import require_operational

SCORES = "scores.csv"
# the dates in an NSE file name, which may carry a copy's ` (2)` or the inbox's `-<sha8>`
_DATES_IN_NAME = re.compile(
    r"-(\d\d-\d\d-\d{4})-to-(\d\d-\d\d-\d{4})(?: \(\d+\))?(?:-[0-9a-f]{8})?$"
)


def _covered_to(data_dir: Path, table: Path) -> date:
    """The last day whose corporate actions the table can know. The rebuild downloads nothing, so
    this is how far the NSE files it was built from go: each covers from the start date in its name
    to the earlier of its download day and the end date. They count only while they join up, so a
    gap ends the coverage. Never past the day the table was built; `date.min` with no file.

    A file counts only if the table names it as a row's source, so one filed since the rebuild
    does not. The download day is the inbox's record of it (a filed copy is dated when filed),
    else the file's own time."""
    retrieved = {row.get("path"): row.get("retrieved_at") for row in inbox.read_manifest(data_dir)}
    built_from = set(pl.read_parquet(table, columns=["source"])["source"].drop_nulls())
    built = datetime.fromtimestamp(table.stat().st_mtime, IST)
    spans: list[tuple[date, date]] = []
    for file in data_dir.joinpath(*corporate_actions.RAW_FOLDER).glob("*.csv"):
        named = _DATES_IN_NAME.search(file.stem)
        if not named or file.name not in built_from or file.stat().st_mtime > built.timestamp():
            continue
        first, last = (datetime.strptime(d, "%d-%m-%Y").date() for d in named.groups())  # noqa: DTZ007
        recorded = retrieved.get(file.relative_to(data_dir).as_posix())
        got = (
            datetime.fromisoformat(recorded)
            if recorded
            else datetime.fromtimestamp(file.stat().st_mtime, IST)
        )
        spans.append((first, min(got.astimezone(IST).date(), last)))
    covered = date.min
    for first, last in sorted(spans):
        if covered != date.min and first > covered + timedelta(days=1):
            break
        covered = max(covered, last)
    return min(covered, built.date())


def _usable(note: Any) -> dict[str, Any]:
    """The note's date, list and picks, or ValueError if any part is not what `score` expects."""
    date.fromisoformat(note["date"])
    symbols, picks = note["symbols"], note["picks"]
    if not (isinstance(symbols, list) and all(isinstance(s, str) for s in symbols)):
        raise ValueError("symbols")
    for pick in picks:
        horizon = pick["horizon_sessions"]
        if not (
            isinstance(pick["symbol"], str)
            and isinstance(pick["stance"], str)
            and isinstance(horizon, int)
            and horizon > 0
            and isinstance(pick["confidence"], int | float)
        ):
            raise ValueError("pick")
    return {"date": note["date"], "symbols": symbols, "picks": picks}


def _notes(folder: Path) -> tuple[list[dict[str, Any]], int]:
    """Every dated report that can be read, and how many cannot."""
    notes, bad = [], 0
    for file in sorted(folder.glob("????-??-??.json")):
        try:
            notes.append(_usable(json.loads(file.read_text(encoding="utf-8"))))
        except (OSError, ValueError, KeyError, TypeError):
            bad += 1
    return notes, bad


def run(data_dir: Path) -> str:
    """Rewrite the score file from every report. Returns a note with no price or return in it."""
    require_operational("advisor_score.run")
    folder = advisor.folder(data_dir)
    notes, bad = _notes(folder)
    unread = f"; {bad} unreadable report(s)" if bad else ""
    if not notes:
        return f"no picks yet{unread}"
    first = min(date.fromisoformat(n["date"]) for n in notes)
    wanted = sorted({s for n in notes for s in n["symbols"]})
    prices = (
        scan_prices(data_dir)
        .filter(pl.col("date") > first, pl.col("series") == "EQ", pl.col("symbol").is_in(wanted))
        .collect()
    )
    if prices.is_empty():
        return f"no prices since the first pick{unread}"
    table = data_dir / "reference" / corporate_actions.TABLE_NAME
    if not table.is_file():  # without it a split would be scored as a fall
        raise corporate_actions.ActionsError(f"no {table.name}: run `qp data actions`")
    found = pl.read_parquet_metadata(table).get(corporate_actions.FORMAT_KEY)
    if found != corporate_actions.TABLE_FORMAT:  # an older one has no demerger rows
        raise corporate_actions.ActionsError(f"{table.name} is out of date: run `qp data actions`")
    history_file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    history = pl.read_parquet(history_file) if history_file.is_file() else None
    asof = prices["date"].max()
    assert isinstance(asof, date)  # not empty, checked above
    # read here: `read_actions` stops at the holdout, and these picks are all after it
    adjusted = corporate_actions.adjusted_prices(prices, pl.read_parquet(table), asof, history)
    if "price_break" not in adjusted.columns:  # added only where a demerger is due
        adjusted = adjusted.with_columns(pl.lit(False).alias("price_break"))
    adjusted = adjusted.select("symbol", "date", "price_break", open="adj_open", close="adj_close")
    scored = advisor.score(notes, adjusted, known_to=_covered_to(data_dir, table))
    partial = folder / f"{SCORES}.tmp"
    scored.write_csv(partial)
    os.replace(partial, folder / SCORES)
    done = scored.filter(pl.col("status") == "scored").height
    stale = scored.filter(pl.col("status") == "actions_out_of_date").height
    waiting = ""
    if stale:
        waiting = f"; {stale} awaiting a newer NSE corporate-actions file, then `qp data actions`"
    return f"{done} pick(s) scored{waiting}{unread}"
