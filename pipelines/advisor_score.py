"""Score the morning advisor's dated picks against what prices then did (proposal 2026-12-30).

The picks are recent, so this reads 2025-and-later prices: it is named in
`qp.validation.guard.OPERATIONAL`. It hands back a count only. The returns go to
`reports/advisor/scores.csv`, which is for the owner: research must not read it (CLAUDE.md rule 5).
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from pipelines import advisor
from qp.data import corporate_actions
from qp.data.store import scan_prices

SCORES = "scores.csv"


def _notes(folder: Path) -> tuple[list[dict[str, Any]], int]:
    """Every dated report that can be read, and how many cannot."""
    notes, bad = [], 0
    for file in sorted(folder.glob("????-??-??.json")):
        try:
            note = json.loads(file.read_text(encoding="utf-8"))
            date.fromisoformat(note["date"])
            notes.append({k: note[k] for k in ("date", "symbols", "picks")})
        except (OSError, ValueError, KeyError, TypeError):
            bad += 1
    return notes, bad


def run(data_dir: Path) -> str:
    """Rewrite the score file from every report. Returns a note with no price or return in it."""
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
    history_file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    history = pl.read_parquet(history_file) if history_file.is_file() else None
    asof = prices["date"].max()
    assert isinstance(asof, date)  # not empty, checked above
    # read here: `read_actions` stops at the holdout, and these picks are all after it
    adjusted = corporate_actions.adjusted_prices(
        prices, pl.read_parquet(table), asof, history
    ).select("symbol", "date", open="adj_open", close="adj_close")
    scored = advisor.score(notes, adjusted)
    partial = folder / f"{SCORES}.tmp"
    scored.write_csv(partial)
    os.replace(partial, folder / SCORES)
    done = scored.filter(pl.col("status") == "scored").height
    return f"{done} pick(s) scored{unread}"
