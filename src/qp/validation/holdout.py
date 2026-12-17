"""PROTECTED. The locked holdout (CLAUDE.md rule 5).

`research_prices` is the only price loader research code may use. `tests/test_holdout.py` refuses
any import of `qp.data.store` from research, feature, strategy, decision and validation code.

Not here yet: `open_once()`, the one sanctioned read of the holdout, and the ledger entry it
writes (ticket P1-05).
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import polars as pl
import yaml

from qp.data.store import scan_prices

# The config folder is always the repo's own `config/`. The one exception is a pytest run, which may
# point `QP_CONFIG_DIR` at a temporary folder to test this module. Outside pytest the variable is
# ignored, so no process can move the holdout start by setting it.
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
CONFIG_DIR_ENV = "QP_CONFIG_DIR"
PYTEST_ENV = "PYTEST_CURRENT_TEST"  # set by pytest for the length of each test, and only then


def config_path() -> Path:
    """`validation.yaml` in the repo's `config/`; in `$QP_CONFIG_DIR` only while pytest runs."""
    folder = os.environ.get(CONFIG_DIR_ENV) if PYTEST_ENV in os.environ else None
    return (Path(folder) if folder else DEFAULT_CONFIG_DIR) / "validation.yaml"


class HoldoutError(Exception):
    """The holdout start cannot be read, so nothing may be loaded."""


def holdout_start() -> date:
    """`holdout.start` from `config/validation.yaml`. Raises rather than assume a date."""
    path = config_path()
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))["holdout"]["start"]
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise HoldoutError(f"{path}: no usable holdout.start ({error!r})") from error


def research_prices(data_dir: Path) -> pl.LazyFrame:
    """Every stored price row strictly before the holdout start, lazily.

    Takes no date or config argument on purpose: a caller cannot move the cap.
    """
    return scan_prices(data_dir).filter(pl.col("date") < holdout_start())
