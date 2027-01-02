"""The interface every strategy implements (system spec §4) and its parameters.

A strategy is a function of what was known at `asof`: it reads only a `FeatureView`, which never
returns rows with `as_of > asof`. It does not know whether it runs in backtest, paper or live
(CLAUDE.md rule 10). When to call it (the `rebalance` cadence) is the caller's job.

No rows means "no view". `evaluate` says why (`NoView`), and it is logged to `qp.strategies`, so
that bad data that repeats day after day is not silent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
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
_LOG = logging.getLogger("qp.strategies")


class StrategyConfigError(ValueError):
    """`config/strategies.yaml` is missing, incomplete or asks for something not supported."""


class NoViewReason(StrEnum):
    """Why a strategy has no rows. The values are stable: logs and reports may match on them."""

    # the trend
    NO_INDEX_FEATURES = "no_index_features"  # warm-up, or no data for the trend ETF: never had them
    # the trend ETF had them on an earlier session, not on the newest: it has no row there, or the
    # feature store left them out over a gap or a split-like jump (an unapplied split?)
    INDEX_FEATURES_MISSING = "index_features_missing"
    STALE_FEATURES = "stale_features"
    VALUE_NOT_FINITE = "value_not_finite"
    SHORT_HISTORY = "short_history"  # too few sessions to check the window for jumps
    RISK_OFF_GAP = "risk_off_gap"  # the risk-off ETF stopped having rows
    SUSPICIOUS_JUMP = "suspicious_jump"  # a jump or a hole in the window: an unapplied split?
    ETF_NOT_IN_UNIVERSE = "etf_not_in_universe"
    # ranking
    TOO_FEW_ELIGIBLE = "too_few_eligible"
    PARTIAL_UNIVERSE = "partial_universe"


@dataclass(frozen=True)
class NoView:
    reason: NoViewReason
    detail: str


@dataclass(frozen=True)
class StrategyResult:
    """The signals, and why there are none. `no_view` is None whenever `signals` has rows."""

    signals: pl.DataFrame
    no_view: NoView | None = None

    @classmethod
    def none(cls, reason: NoViewReason, detail: str) -> StrategyResult:
        return cls(pl.DataFrame(schema=SIGNAL_SCHEMA), NoView(reason, detail))


def log_no_view(name: str, asof: datetime, result: StrategyResult) -> StrategyResult:
    """Log `result` if it has no view; return it unchanged."""
    if result.no_view is not None:
        _LOG.warning(
            "%s: no view at %s: %s (%s)",
            name,
            asof.isoformat(),
            result.no_view.reason,
            result.no_view.detail,
        )
    return result


class Strategy(Protocol):
    name: str
    role: set[Role]

    def generate(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        """Columns: symbol, score (float), confidence (0..1). Must use only data with
        as_of <= asof. `asof` is timezone-aware. No rows means "no view", never "sell all"."""
        ...

    def evaluate(
        self, asof: datetime, universe: list[str], features: FeatureView
    ) -> StrategyResult:
        """What `generate` returns, plus the reason when that has no rows."""
        ...


@dataclass(frozen=True)
class StrategyConfig:
    role: frozenset[Role]
    rebalance: str | None
    params: dict[str, Any]
    # the fraction of the portfolio a sleeve may use, in backtest, paper and live alike
    capital_share: float | None = None


def load_strategy_config(name: str, path: Path | None = None) -> StrategyConfig:
    """The entry for `name`, read only. `path` defaults to the repo's `config/strategies.yaml`."""
    source = path or CONFIG_FILE
    try:
        entry = yaml.safe_load(source.read_text(encoding="utf-8"))["strategies"][name]
        role = frozenset(entry["role"])
        params = dict(entry["params"])
        rebalance = entry.get("rebalance")
        share = entry.get("capital_share")
        if isinstance(share, bool):
            raise ValueError("capital_share is a number, not true or false")
        share = None if share is None else float(share)
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise StrategyConfigError(f"{source}: no usable entry for {name} ({error!r})") from error
    if not role or not role <= {"sleeve", "signal", "gate"}:
        raise StrategyConfigError(f"{source}: {name} has roles {sorted(role)}")
    if share is not None and not 0 < share <= 1:
        raise StrategyConfigError(f"{source}: {name} has capital_share {share}")
    return StrategyConfig(role, rebalance, params, share)
