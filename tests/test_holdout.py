"""The locked holdout (CLAUDE.md rule 5): research loaders never see it."""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from qp.data.bhavcopy import SCHEMA
from qp.data.store import write_year
from qp.validation.holdout import holdout_start, research_prices

ROOT = Path(__file__).parents[1]
# Code that fits, selects or evaluates strategies. data/ and pipelines/ need the latest sessions.
RESEARCH_PATHS = (
    "research",
    "src/qp/features",
    "src/qp/strategies",
    "src/qp/decision",
    "src/qp/validation",
)
THE_LOADER = "src/qp/validation/holdout.py"


def _store_prices(data_dir: Path, days: list[date]) -> None:
    for year in {day.year for day in days}:
        rows = [day for day in days if day.year == year]
        columns = {name: pl.Series(name, [None] * len(rows), dtype=t) for name, t in SCHEMA.items()}
        frame = pl.DataFrame(columns).with_columns(
            pl.Series("date", rows, dtype=pl.Date),
            pl.lit("ABC").alias("symbol"),
            pl.lit("EQ").alias("series"),
        )
        write_year(data_dir, year, frame)


@pytest.mark.leakage
def test_holdout_start_is_the_configured_date() -> None:
    assert holdout_start() == date(2025, 1, 1)


@pytest.mark.leakage
def test_research_prices_stop_the_day_before_the_holdout(tmp_path: Path) -> None:
    days = [date(2024, 12, 30), date(2024, 12, 31), date(2025, 1, 1), date(2026, 12, 7)]
    _store_prices(tmp_path, days)
    loaded = research_prices(tmp_path).collect()
    assert sorted(loaded["date"].to_list()) == [date(2024, 12, 30), date(2024, 12, 31)]


@pytest.mark.leakage
def test_research_prices_on_an_empty_store_is_empty(tmp_path: Path) -> None:
    assert research_prices(tmp_path).collect().is_empty()


def _holdout_bypasses(source: str) -> list[str]:
    """Ways `source` reaches prices or membership without the holdout cap."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.startswith("qp.data.store")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [a.name for a in node.names]
            if module.startswith("qp.data.store") or (module == "qp.data" and "store" in names):
                found.append(f"from {module} import {', '.join(names)}")
        elif isinstance(node, ast.keyword) and node.arg == "allow_holdout":
            found.append("allow_holdout")
    return found


@pytest.mark.leakage
@pytest.mark.parametrize(
    "source",
    [
        "from qp.data.store import read_prices",
        "from qp.data.store import scan_prices as load",
        "import qp.data.store",
        "import qp.data.store as prices",
        "from qp.data import store",
        "universe(day, allow_holdout=True)",
    ],
)
def test_the_bypass_check_catches(source: str) -> None:
    assert _holdout_bypasses(source)


def _research_sources() -> list[tuple[str, str]]:
    sources = []
    for folder in RESEARCH_PATHS:
        for path in sorted((ROOT / folder).rglob("*")):
            name = path.relative_to(ROOT).as_posix()
            if name == THE_LOADER:
                continue
            if path.suffix == ".py":
                sources.append((name, path.read_text(encoding="utf-8")))
            elif path.suffix == ".ipynb":
                cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
                code = [
                    line
                    for cell in cells
                    if cell["cell_type"] == "code"
                    for line in "".join(cell["source"]).splitlines()
                    if not line.lstrip().startswith(("%", "!"))  # notebook magics are not Python
                ]
                sources.append((name, "\n".join(code)))
    return sources


@pytest.mark.leakage
def test_no_research_code_bypasses_the_holdout_cap() -> None:
    bypasses = {
        name: found for name, source in _research_sources() if (found := _holdout_bypasses(source))
    }
    assert not bypasses
