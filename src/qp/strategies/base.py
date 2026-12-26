"""The interface every strategy implements (system spec §4) and its parameters.

A strategy is a function of what was known at `asof`: it reads only a `FeatureView`, which never
returns rows with `as_of > asof`. It does not know whether it runs in backtest, paper or live
(CLAUDE.md rule 10). When to call it (the `rebalance` cadence) is the caller's job.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import polars as pl
import yaml

from qp.features.store import FeatureView

Role = Literal["sleeve", "signal", "gate"]

SIGNAL_SCHEMA: dict[str, type[pl.DataType]] = {
    "symbol": pl.String,
    "score": pl.Float64,
    "confidence": pl.Float64,
}

CONFIG_FILE = Path(__file__).resolve().parents[3] / "config" / "strategies.yaml"


class StrategyConfigError(ValueError):
    """`config/strategies.yaml` is missing, incomplete or asks for something not supported."""


class Strategy(Protocol):
    name: str
    role: set[Role]

    def generate(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        """Columns: symbol, score (float), confidence (0..1). Must use only data with
        as_of <= asof. `asof` is timezone-aware. No rows means "no view", never "sell all"."""
        ...


@dataclass(frozen=True)
class StrategyConfig:
    role: frozenset[Role]
    rebalance: str | None
    params: dict[str, Any]


def load_strategy_config(name: str, path: Path | None = None) -> StrategyConfig:
    """The entry for `name`, read only. `path` defaults to the repo's `config/strategies.yaml`."""
    source = path or CONFIG_FILE
    try:
        entry = yaml.safe_load(source.read_text(encoding="utf-8"))["strategies"][name]
        role = frozenset(entry["role"])
        params = dict(entry["params"])
        rebalance = entry.get("rebalance")
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise StrategyConfigError(f"{source}: no usable entry for {name} ({error!r})") from error
    if not role or not role <= {"sleeve", "signal", "gate"}:
        raise StrategyConfigError(f"{source}: {name} has roles {sorted(role)}")
    return StrategyConfig(role, rebalance, params)
