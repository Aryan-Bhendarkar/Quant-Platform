"""Nifty 200 momentum, volatility-scaled (system spec §4): the top N stocks by risk-adjusted 6 and
12-month return, skipping the last month, gated by the index trend filter.

Score: for each lookback, `ret_<m>m_skip1 / vol_60d`, turned into a z-score across the eligible
names; the score is the mean of the z-scores. `ret_6m_skip1` is close[t-21] / close[t-126] - 1.
`vol_60d` is the longest volatility the feature store holds; the NSE momentum indices use one
year, so this is not a replication of them.

Universe: passed in by the caller, who must make it point-in-time (the members as they were at
`asof`, CLAUDE.md rule 2). This module cannot check that. Nifty 200 membership history is NOT
held; `qp.data.liquidity_universe.liquid(200, ...)` is a substitute for it, not the index, and
carries its own `coverage` stamp. Never pass today's constituents for a past date. The two ETFs of
the trend filter are never ranked; any other fund in the universe would be.

Eligible: in the universe, with every feature dated the same session as the index features (so a
halted, delisted or newly listed stock is out, and so is one whose window the store left out over
missing sessions or a jump: an older value never stands in), every feature finite, and a volatility
above `MIN_VOL`.

Output of `generate` (call it at the monthly rebalance; the cadence is the caller's job):

- trend on: exactly `top_n` rows, best first, `score` = the momentum score, `confidence` 1.0.
- trend off (defensive mode): one row, the trend filter's risk-off ETF with `score` 1.0, whether
  or not it is in `universe`. It means: hold that ETF instead of the stocks.
- no rows (no view, keep what is held, never "sell all"): the trend is unknown (warm-up, no index
  data, stale index features), fewer than `top_n` names are eligible, or the eligible names are
  under `MIN_ELIGIBLE_SHARE` of the stocks in `universe` (a partial data day). Unknown is NOT
  treated as off: missing data must not trigger selling. Stale data is the risk engine's kill
  switch. `evaluate` names which (`NoViewReason`; for an unknown trend, the trend filter's
  reason), and it is logged.

The trend filter is read at every call, so between monthly calls nothing here goes defensive.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import polars as pl

from qp.features.store import FeatureView
from qp.strategies.base import (
    SIGNAL_SCHEMA,
    NoViewReason,
    Role,
    StrategyConfigError,
    StrategyResult,
    load_strategy_config,
    log_no_view,
)
from qp.strategies.index_trend_filter import IndexTrendFilter

NAME = "nifty200_momentum"
VOL_FEATURE = "vol_60d"
# Annualised. A guard against dividing by a numerically zero volatility (a price that never moves).
MIN_VOL = 1e-6
# Below this share of the stocks asked about being eligible, the data is too partial to rank: no
# view. Measured in docs/tickets/P1-06 (normal month starts are 0.82 or more).
MIN_ELIGIBLE_SHARE = 0.8
# The skip-month returns the feature store holds (`qp.features.compute`).
_RETURN_FEATURES = {3: "ret_3m_skip1", 6: "ret_6m_skip1", 12: "ret_12m_skip1"}
_SKIP_MONTHS = 1


class Nifty200Momentum:
    name = NAME

    def __init__(self, config_file: Path | None = None) -> None:
        config = load_strategy_config(NAME, config_file)
        params = config.params
        try:
            self.lookbacks = tuple(int(months) for months in params["lookbacks_months"])
            self._features = [_RETURN_FEATURES[months] for months in self.lookbacks]
            skip = params["skip_recent_months"]
            self.top_n = int(params["top_n"])
        except (KeyError, TypeError, ValueError) as error:
            raise StrategyConfigError(
                f"{NAME}: parameter missing or without a stored feature ({error!r}); "
                f"lookbacks_months from {sorted(_RETURN_FEATURES)}"
            ) from error
        if not self._features or skip != _SKIP_MONTHS or self.top_n < 1:
            raise StrategyConfigError(
                f"{NAME}: needs at least one lookback, skip_recent_months {_SKIP_MONTHS} and "
                "top_n of 1 or more"
            )
        self.role: set[Role] = set(config.role)
        self.rebalance = config.rebalance
        self._trend = IndexTrendFilter(config_file)

    @property
    def defensive_symbol(self) -> str:
        return self._trend.risk_off

    def generate(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        return self.evaluate(asof, universe, features).signals

    def evaluate(
        self, asof: datetime, universe: list[str], features: FeatureView
    ) -> StrategyResult:
        return log_no_view(self.name, asof, self._decide(asof, universe, features))

    def _decide(self, asof: datetime, universe: list[str], features: FeatureView) -> StrategyResult:
        trend = self._trend.read(asof, self._trend.symbols, features)
        if trend.no_view is not None:
            return trend
        held = trend.signals.filter(pl.col("score") == 1.0)["symbol"].item()
        if held == self._trend.risk_off:
            row = {"symbol": held, "score": 1.0, "confidence": 1.0}
            return StrategyResult(pl.DataFrame([row], schema=SIGNAL_SCHEMA))
        ranked = self._ranked(asof, universe, features)
        asked = len(set(universe) - set(self._trend.symbols))
        counts = f"{ranked.height} of {asked} names eligible"
        if ranked.height < self.top_n:
            return StrategyResult.none(
                NoViewReason.TOO_FEW_ELIGIBLE, f"{counts}, {self.top_n} needed"
            )
        if ranked.height / asked < MIN_ELIGIBLE_SHARE:
            return StrategyResult.none(
                NoViewReason.PARTIAL_UNIVERSE, f"{counts}, under {MIN_ELIGIBLE_SHARE:.0%}"
            )
        return StrategyResult(ranked.head(self.top_n))

    def _ranked(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        """Every eligible name with its score, best first (ties by symbol)."""
        stocks = sorted(set(universe) - set(self._trend.symbols))
        wanted = [*self._features, VOL_FEATURE]
        # the full store does not fit in memory: ask only for these rows
        latest = features.latest(asof, symbols=[*stocks, self._trend.risk_on], feature_names=wanted)
        session = latest.filter(pl.col("symbol") == self._trend.risk_on)["date"].max()
        wide = (
            latest.filter((pl.col("date") == session) & pl.col("symbol").is_in(stocks))
            .pivot(on="feature_name", index="symbol", values="value")
            .sort("symbol")
        )
        if not set(wanted) <= set(wide.columns):
            return pl.DataFrame(schema=SIGNAL_SCHEMA)
        # is_finite is null for a missing feature, so the filter drops those too. NaN must go before
        # the comparison: Polars orders NaN above every number, so it would pass `> MIN_VOL`.
        eligible = wide.filter(
            pl.all_horizontal(pl.col(wanted).is_finite()), pl.col(VOL_FEATURE) > MIN_VOL
        )
        zscores = []
        for name in self._features:
            ratio = pl.col(name) / pl.col(VOL_FEATURE)
            spread = ratio.std()
            zscores.append(
                pl.when(spread > 0).then((ratio - ratio.mean()) / spread).otherwise(0.0).alias(name)
            )
        return (
            eligible.select("symbol", *zscores)
            .select(
                "symbol",
                pl.mean_horizontal(self._features).alias("score"),
                pl.lit(1.0).alias("confidence"),
            )
            .sort("score", "symbol", descending=[True, False])
        )


@dataclass(frozen=True)
class Turnover:
    """Weight bought and sold in one rebalance, as fractions of the portfolio."""

    bought: float
    sold: float

    @property
    def traded(self) -> float:
        """Both sides together: 2.0 is a complete change of a fully invested book."""
        return self.bought + self.sold


def turnover(previous: Mapping[str, float], target: Mapping[str, float]) -> Turnover:
    """Turnover from the `previous` weights to the `target` weights (symbol to fraction).

    A symbol missing on one side has weight 0; cash is not a symbol. Price drift between
    rebalances is the caller's job: pass the weights as they stand before trading. This is not a
    cost: costs and tax need order values, dates and `qp.validation.costs`.
    """
    for weight in (*previous.values(), *target.values()):
        if not math.isfinite(weight) or weight < 0:
            raise ValueError(f"weight must be finite and not negative, got {weight!r}")
    changes = [target.get(s, 0.0) - previous.get(s, 0.0) for s in previous.keys() | target.keys()]
    return Turnover(
        bought=math.fsum(c for c in changes if c > 0),
        sold=math.fsum(-c for c in changes if c < 0),
    )
