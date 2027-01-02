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
from qp.validation.holdout import HoldoutError, holdout_start, research_prices

ROOT = Path(__file__).parents[1]
# Everything under research/ and src/qp/ is checked except these, which need the latest sessions
# (ingestion, data checks, the CLI) or are the sanctioned loader itself. A new package that needs
# uncapped prices has to be added here, where a reviewer sees it.
UNCAPPED = (
    # The loaders themselves (review item 5's five named files).
    "src/qp/data/store.py",
    "src/qp/data/update.py",
    "src/qp/data/verify.py",
    "src/qp/data/smartapi.py",
    "src/qp/data/third_party.py",
    # Ingestion modules that import those loaders, and the daily run. Named one by one so a file
    # added beside them is checked, not exempted by its folder. security_master.py and
    # universe_membership.py are exempt as ingestion; checked on 2026-12-17:
    # research/ does not import them (test_research_never_names_the_ingestion_modules).
    "src/qp/data/bhavcopy.py",
    "src/qp/data/broker_jobs.py",
    "src/qp/data/inbox.py",
    "src/qp/data/nse_circulars.py",
    "src/qp/data/nse_files.py",
    "src/qp/data/nse_mcp.py",
    "src/qp/data/nse_web.py",
    # P0-22: downloads the official bhavcopy into the inbox and imports it (ADR 0020); ingestion.
    "src/qp/data/official_bhavcopy.py",
    "src/qp/data/security_master.py",
    "src/qp/data/universe_membership.py",
    "pipelines/daily.py",
    "pipelines/steps.py",
    # Scores the advisor's picks on live prices (proposal 2026-12-30); hands out no price or return.
    "pipelines/advisor_score.py",
    # News ingestion (ADR 0018): imports data helpers (calendar, nse_web), reads no prices.
    "src/qp/data/announcements.py",
    # P1-11: downloads NSE's price band list through nse_web; symbols and bands, no prices.
    "src/qp/data/price_bands.py",
    "src/qp/data/regulator_feeds.py",
    "pipelines/news.py",
    "src/qp/cli.py",
    # P1-10: `qp status` and `qp report daily` check the latest closes (ADR 0024); operational,
    # and they show no price and no return.
    "src/qp/monitor/status.py",
    "src/qp/validation/holdout.py",
    # The lock itself (P1-05): holds the config-folder setting moved out of holdout.py.
    "src/qp/validation/guard.py",
)
# A file that is checked like any other, but for these exact imports. pipelines/paper.py gates live
# paper orders on the recent closes (ADR 0024); it refuses a caller that is not operational.
FILE_ALLOWED = {
    "pipelines/paper.py": {
        # P1-13: `LiveInputs`, the practice account's data, and its ex-dates reader. Both apply
        # require_operational to their caller.
        "from qp.data import corporate_actions",
        "from qp.data import quality",
        "from qp.data import price_bands",
        "from qp.data import risk_flags",
        "from qp.data import sectors",
        "from qp.data import security_master",
        "from qp.data.calendar import IST",
        "from qp.data.calendar import CalendarError",
        "from qp.data.calendar import NseCalendar",
        "from qp.data.nse_mcp import HELD_SERIES",
        "from qp.data.nse_mcp import close_verification",
        "from qp.data.smartapi import read_broker_prices",
        "from qp.data.store import scan_prices",
        "from qp.validation.guard import require_operational",
        # who called a `LiveInputs` method, past pipelines/practice.py (which drives it)
        "from qp.validation.guard import OPERATIONAL",
        "from qp.validation.guard import opened",
        "from qp.validation.holdout import HoldoutError",
    }
}
# The only names checked code may import from the data layer or the holdout module.
ALLOWED = {
    "qp.cli": set[str](),  # imports the uncapped loader, so nothing may be taken from it
    "qp.validation.holdout": {"research_prices", "holdout_start", "HoldoutError"},
    "qp.validation.guard": {"research_end"},
    "qp.data.universe_membership": {"universe", "UniverseError"},
    # P1-10: these import the data layer, so only names that hand out no prices may be taken
    "qp.monitor.status": {"Snapshot", "collect", "report_markdown", "status_lines"},
    "pipelines.daily": {"max_pending_sessions"},
    "pipelines.steps": {"allowed_etfs"},
}


# packages whose attributes reach a guarded module
PARENTS = ("qp", "qp.validation", "qp.monitor", "pipelines")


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
def test_the_config_folder_comes_from_qp_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 6: the folder is a setting, not a count of parent directories."""
    (tmp_path / "validation.yaml").write_text("holdout:\n  start: 2031-03-04\n", encoding="utf-8")
    monkeypatch.setenv("QP_CONFIG_DIR", str(tmp_path))
    assert holdout_start() == date(2031, 3, 4)


@pytest.mark.leakage
def test_qp_config_dir_is_ignored_outside_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a test run the repo config is the only one, so no process can move the cap."""
    (tmp_path / "validation.yaml").write_text("holdout:\n  start: 2031-03-04\n", encoding="utf-8")
    monkeypatch.setenv("QP_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    assert holdout_start() == date(2025, 1, 1)


@pytest.mark.leakage
def test_a_missing_config_folder_still_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QP_CONFIG_DIR", str(tmp_path / "nowhere"))
    with pytest.raises(HoldoutError, match="nowhere"):
        holdout_start()
    with pytest.raises(HoldoutError):
        research_prices(tmp_path)


@pytest.mark.leakage
def test_research_prices_stop_the_day_before_the_holdout(tmp_path: Path) -> None:
    days = [date(2024, 12, 30), date(2024, 12, 31), date(2025, 1, 1), date(2026, 12, 7)]
    _store_prices(tmp_path, days)
    loaded = research_prices(tmp_path).collect()
    assert sorted(loaded["date"].to_list()) == [date(2024, 12, 30), date(2024, 12, 31)]


@pytest.mark.leakage
def test_research_prices_on_an_empty_store_is_empty(tmp_path: Path) -> None:
    assert research_prices(tmp_path).collect().is_empty()


def _absolute(node: ast.ImportFrom, path: str) -> str:
    """The module a `from ... import` names, with relative dots resolved against `path`."""
    if not node.level:
        return node.module or ""
    package = path.removeprefix("src/").removesuffix(".py").split("/")[: -node.level]
    return ".".join([*package, *([node.module] if node.module else [])])


def _guarded(module: str) -> bool:
    # these pipelines read recent prices, so research code may not name them either
    return (
        module in ("qp.data", "pipelines.paper", "pipelines.news", "pipelines.advisor_score")
        or module.startswith("qp.data.")
        or module in ALLOWED
    )


def _holdout_bypasses(source: str, path: str = "src/qp/features/x.py") -> list[str]:
    """Ways `source` could reach prices or membership without the holdout cap.

    A static check: it catches the ordinary import paths, not someone determined to evade it.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [
                a.name
                for a in node.names
                # without `as`, `import qp.x` binds `qp` and so reaches every loaded loader
                if _guarded(a.name)
                or a.name == "importlib"
                or a.name in PARENTS
                or (a.name.startswith(("qp.", "pipelines.")) and a.asname is None)
            ]
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node, path)
            for name in (a.name for a in node.names):
                full = f"{module}.{name}"
                if (
                    module == "importlib"
                    or (_guarded(module) and name not in ALLOWED.get(module, set()))
                    or (module in PARENTS and _guarded(full))
                ):
                    found.append(f"from {module} import {name}")
        elif isinstance(node, ast.keyword) and node.arg == "allow_holdout":
            found.append("allow_holdout")
        elif isinstance(node, ast.Name) and node.id == "__import__":
            found.append("__import__")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and (
                # the advisor's returns on holdout prices: for the owner only
                node.value.endswith("scores.csv") or "reports/advisor" in node.value
            )
        ):
            found.append(node.value)
        elif isinstance(node, ast.Constant) and node.value in (
            "prices_daily",
            "QP_CONFIG_DIR",
            "PYTEST_CURRENT_TEST",
        ):
            # these two together move the holdout start inside a test run
            found.append(str(node.value))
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
        "from qp import data",
        "import qp.data",
        "import qp",
        "from ..data.store import read_prices",
        "from ..data import store",
        "from qp.data.smartapi import scan_prices",
        "from qp.data.third_party import read_year",
        "from qp.validation.holdout import scan_prices",
        "from qp.validation import holdout",
        "from ..validation.holdout import scan_prices",
        "import qp.validation.holdout",
        "import importlib",
        "from importlib import import_module",
        "__import__('qp.data.store')",
        "pl.scan_parquet(folder / 'prices_daily')",
        "os.environ['QP_CONFIG_DIR'] = '/tmp/later'",
        "os.environ['PYTEST_CURRENT_TEST'] = 'x'",
        "universe(day, allow_holdout=True)",
        "from qp.cli import scan_prices",
        "from qp.validation import guard",
        "from qp.validation.guard import _LOOK",
        "from qp.validation.guard import OPERATIONAL",
        "from qp.validation.holdout import open_once",
        "from qp import cli",
        "import qp.cli as cli",
        "from qp.monitor import status",
        "from ..monitor import status",
        "import qp.monitor.status",
        "import qp.monitor as monitor",
        "from qp.monitor.status import nse_mcp",
        "from qp.monitor.status import daily_symbols",
        "from pipelines import steps",
        "from pipelines import daily",
        "import pipelines.steps as steps",
        "import pipelines.daily as daily",
        "import pipelines",
        "from pipelines.steps import scan_prices",
        "from pipelines.steps import daily_symbols",
        "from pipelines.daily import run_daily",
        "import qp.validation.costs",
        "from pipelines.paper import close_check",
        "from pipelines import paper",
        "import pipelines.paper as paper",
        "from pipelines import advisor_score",
        "from pipelines.advisor_score import run",
        "import pipelines.advisor_score as scoring",
        "from pipelines import news",
        "from pipelines.news import news_job",
        'open(folder / "scores.csv")',
        'open("reports/advisor/scores.csv")',
    ],
)
def test_the_bypass_check_catches(source: str) -> None:
    assert _holdout_bypasses(source)


@pytest.mark.leakage
@pytest.mark.parametrize(
    "source",
    [
        "from qp.validation.holdout import research_prices",
        "from qp.data.universe_membership import universe",
        "from ..validation.holdout import holdout_start",
        "from qp.validation.costs import charges",
        "import qp.validation.costs as costs",
        "from .base import Strategy",
        "from qp.monitor.status import Snapshot, collect, report_markdown, status_lines",
        "from pipelines.daily import max_pending_sessions",
        "from pipelines.steps import allowed_etfs",
        "from pipelines import notify",
    ],
)
def test_the_bypass_check_allows(source: str) -> None:
    assert not _holdout_bypasses(source)


def _research_sources() -> list[tuple[str, str]]:
    sources = []
    paths = [
        *(ROOT / "research").rglob("*"),
        *(ROOT / "src/qp").rglob("*"),
        *(ROOT / "pipelines").rglob("*"),
    ]
    for path in sorted(paths):
        name = path.relative_to(ROOT).as_posix()
        if name in UNCAPPED:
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
def test_the_bypass_check_reads_the_research_packages() -> None:
    """A renamed folder must not leave the check passing over nothing."""
    names = [name for name, _ in _research_sources()]
    for package in ("features", "strategies", "decision", "llm", "validation"):
        assert any(name.startswith(f"src/qp/{package}/") for name in names), package
    assert (ROOT / "research").is_dir()


@pytest.mark.leakage
def test_research_never_names_the_ingestion_modules() -> None:
    """Nothing under research/ refers to the two exempt modules that read prices or the universe."""
    named = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "research").rglob("*")
        if path.is_file()
        and any(
            word in path.read_text(encoding="utf-8", errors="ignore")
            for word in ("security_master", "universe_membership")
        )
    ]
    assert not named


@pytest.mark.leakage
def test_only_named_files_are_uncapped() -> None:
    """A folder entry would exempt every file added under it, a loader included (review item 5)."""
    for entry in UNCAPPED:
        assert entry.endswith(".py"), entry
        assert (ROOT / entry).is_file(), entry


@pytest.mark.leakage
def test_a_new_loader_under_qp_data_and_pipelines_is_checked() -> None:
    names = [name for name, _ in _research_sources()]
    assert "src/qp/data/calendar.py" in names  # not named in UNCAPPED, so it is scanned
    assert "src/qp/data/store.py" not in names
    assert any(name.startswith("pipelines/") for name in names)  # state.py, notify.py


@pytest.mark.leakage
def test_no_research_code_bypasses_the_holdout_cap() -> None:
    bypasses = {
        name: found
        for name, source in _research_sources()
        if (
            found := [
                x for x in _holdout_bypasses(source, name) if x not in FILE_ALLOWED.get(name, ())
            ]
        )
    }
    assert not bypasses


@pytest.mark.leakage
def test_a_file_with_an_allowance_is_still_checked_for_everything_else() -> None:
    assert set(FILE_ALLOWED) == {"pipelines/paper.py"}
    assert not set(FILE_ALLOWED) & set(UNCAPPED)
    source = "from qp.data.store import read_prices"
    assert set(_holdout_bypasses(source)) - FILE_ALLOWED["pipelines/paper.py"]
