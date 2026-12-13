"""PROTECTED. The locked holdout (CLAUDE.md rule 5).

`research_prices` is the only price loader research code may use. `tests/test_holdout.py` refuses
any import of `qp.data.store` from research, feature, strategy, decision and validation code.

Not here yet: `open_once()`, the one sanctioned read of the holdout, and the ledger entry it
writes (ticket P1-05).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import yaml

from qp.data.store import scan_prices

CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"


class HoldoutError(Exception):
    """The holdout start cannot be read, so nothing may be loaded."""


def holdout_start() -> date:
    """`holdout.start` from `config/validation.yaml`. Raises rather than assume a date."""
    try:
        value = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))["holdout"]["start"]
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise HoldoutError(f"{CONFIG_PATH}: no usable holdout.start ({error!r})") from error


def research_prices(data_dir: Path) -> pl.LazyFrame:
    """Every stored price row strictly before the holdout start, lazily.

    Takes no date or config argument on purpose: a caller cannot move the cap.
    """
    return scan_prices(data_dir).filter(pl.col("date") < holdout_start())
