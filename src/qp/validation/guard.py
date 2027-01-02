"""PROTECTED. The lock on the holdout (CLAUDE.md rule 5): who may load what.

Imports nothing from `qp`, so every loader can use it.

* `research_end()` is the exclusive upper bound for research loaders: `holdout.start`, except inside
  the one look of `qp.validation.holdout.open_once`.
* `require_operational()` protects the uncapped loaders that ingestion and the daily run need. It
  refuses any caller whose source file is not named in `OPERATIONAL`: notebooks, scripts, research,
  feature and strategy code.

There is no argument, setting or environment variable that switches the allowance on. It needs both
a flag that only `open_once` sets after it has recorded the look, and `open_once` itself on the call
stack. Python cannot stop code that patches this module or reads the Parquet files by path.
"""

from __future__ import annotations

import os
import sys
from contextvars import ContextVar
from datetime import date
from pathlib import Path
from types import CodeType

import yaml

# The config folder is always the repo's own `config/`. The one exception is a pytest run, which may
# point `QP_CONFIG_DIR` at a temporary folder. Outside pytest the variable is ignored.
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
CONFIG_DIR_ENV = "QP_CONFIG_DIR"
PYTEST_ENV = "PYTEST_CURRENT_TEST"  # set by pytest for the length of each test, and only then

_ROOT = Path(__file__).resolve().parents[3]


def _normal(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(path))


# The files that may call an uncapped loader, named one by one.
OPERATIONAL = frozenset(
    _normal(_ROOT / name)
    for name in (
        "src/qp/cli.py",
        "src/qp/data/announcements.py",
        "src/qp/data/broker_jobs.py",
        "src/qp/data/inbox.py",
        "src/qp/data/nse_mcp.py",
        "src/qp/data/official_bhavcopy.py",
        "src/qp/data/security_master.py",
        "src/qp/data/smartapi.py",
        "src/qp/data/store.py",
        "src/qp/data/third_party.py",
        "src/qp/data/update.py",
        "src/qp/data/verify.py",
        # P1-10: `qp status` and `qp report daily` verify the latest closes (ADR 0024). It reads
        # recent sessions and hands back counts, verification reasons and symbol names, with no
        # price, volume or return. The entry is per file, so any code may call its `collect()`.
        "src/qp/monitor/status.py",
        "src/qp/validation/holdout.py",  # research_prices, which filters
        "pipelines/daily.py",
        # scores the advisor's picks (proposal 2026-12-30). It hands back a count, never a price.
        "pipelines/advisor_score.py",
        "pipelines/news.py",
        # close_check (ADR 0024, P1-09): live gating of paper orders. It applies
        # require_operational to its own caller, so it is no way round for research.
        "pipelines/paper.py",
        "pipelines/steps.py",
    )
)

_LOOK: ContextVar[bool] = ContextVar("qp_holdout_look", default=False)
_OPENERS: list[CodeType] = []  # `open_once`'s code, put here by `qp.validation.holdout`


class HoldoutError(Exception):
    """Holdout data was asked for outside `open_once`, or the holdout start cannot be read."""


def testing() -> bool:
    """A pytest run, the only place a caller's config is honoured."""
    return PYTEST_ENV in os.environ and "pytest" in sys.modules


def config_path() -> Path:
    """`validation.yaml` in the repo's `config/`; in `$QP_CONFIG_DIR` only while pytest runs."""
    folder = os.environ.get(CONFIG_DIR_ENV) if testing() else None
    return (Path(folder) if folder else DEFAULT_CONFIG_DIR) / "validation.yaml"


def holdout_start() -> date:
    """`holdout.start` from `config/validation.yaml`. Raises rather than assume a date."""
    path = config_path()
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))["holdout"]["start"]
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise HoldoutError(f"{path}: no usable holdout.start ({error!r})") from error


def opened() -> bool:
    """True only inside the look `open_once` has recorded."""
    if not _LOOK.get():
        return False
    frame = sys._getframe()
    while frame is not None:
        if frame.f_code in _OPENERS:
            return True
        frame = frame.f_back  # type: ignore[assignment]
    return False


def research_end() -> date:
    """Research loaders return rows strictly before this date."""
    return date.max if opened() else holdout_start()


def _is_operational(filename: str) -> bool:
    return _normal(filename) in OPERATIONAL


def require_operational(what: str) -> None:
    """Call first thing in an uncapped loader: refuses unless the loader's caller is operational."""
    if opened():
        return
    caller = sys._getframe(2).f_code.co_filename
    if not _is_operational(caller):
        raise HoldoutError(
            f"{what} would load the locked holdout (holdout.start {holdout_start()}, CLAUDE.md "
            f"rule 5), and {caller} may not: research uses "
            "qp.validation.holdout.research_prices; only open_once() reads the holdout"
        )


def require_years(folder: Path, what: str) -> None:
    """`require_operational` for a `year=YYYY` Parquet store, judged by its folder names, so
    nothing is read. A year the holdout starts in counts as holdout."""
    years = [int(part.name.removeprefix("year=")) for part in folder.glob("year=*")]
    if years and max(years) >= holdout_start().year and not opened():
        caller = sys._getframe(2).f_code.co_filename
        if not _is_operational(caller):
            raise HoldoutError(
                f"{what} would load the locked holdout (holdout.start {holdout_start()}, "
                f"CLAUDE.md rule 5), and {caller} may not: research uses "
                "qp.validation.holdout.research_prices; only open_once() reads the holdout"
            )
