"""Index trend filter (system spec §4): hold the Nifty 50 ETF while it is above its 200-day
moving average OR its 12-month return is positive; otherwise hold the liquid ETF.

The trend is read from the risk-on ETF's own features (`ma200_dist`, `ret_<lookback>m`). Both
comparisons are strict: exactly on the average with a zero return is risk-off.

Output: one row for each of the two ETFs that is in `universe`; `score` 1.0 for the one to hold and
0.0 for the other, `confidence` 1.0 (a fixed rule). No rows means the trend is unknown: warm-up, no
data, or features older than `MAX_STALE_DAYS`.

The features are built from adjusted prices, so a split of the ETF that is not in the applied
corporate actions corrupts the signal for up to a year.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from qp.features.store import FeatureView
from qp.strategies.base import SIGNAL_SCHEMA, Role, StrategyConfigError, load_strategy_config

NAME = "index_trend_filter"
# Calendar days. NSE is never shut this long, so older features mean the data is not up to date.
MAX_STALE_DAYS = 10
_IST = timezone(timedelta(hours=5, minutes=30))
# The windows the feature store holds (`qp.features.compute`).
_MA_FEATURES = {200: "ma200_dist"}
_RETURN_FEATURES = {1: "ret_1m", 3: "ret_3m", 6: "ret_6m", 12: "ret_12m"}


class IndexTrendFilter:
    name = NAME

    def __init__(self, config_file: Path | None = None) -> None:
        config = load_strategy_config(NAME, config_file)
        params = config.params
        try:
            self._ma_feature = _MA_FEATURES[params["ma_days"]]
            self._return_feature = _RETURN_FEATURES[params["lookback_months"]]
            self.risk_on = str(params["risk_on_etf"])
            self.risk_off = str(params["risk_off_etf"])
        except (KeyError, TypeError) as error:
            raise StrategyConfigError(
                f"{NAME}: parameter missing or without a stored feature ({error!r}); "
                f"ma_days in {sorted(_MA_FEATURES)}, lookback_months in {sorted(_RETURN_FEATURES)}"
            ) from error
        if self.risk_on == self.risk_off:
            raise StrategyConfigError(f"{NAME}: risk_on_etf and risk_off_etf are the same")
        self.role: set[Role] = set(config.role)
        self.rebalance = config.rebalance

    @property
    def symbols(self) -> list[str]:
        """The two ETFs, risk-on first: the universe this strategy chooses from."""
        return [self.risk_on, self.risk_off]

    def generate(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        risk_on = self._risk_on(asof, features)
        if risk_on is None:
            return pl.DataFrame(schema=SIGNAL_SCHEMA)
        held = self.risk_on if risk_on else self.risk_off
        rows = [
            {"symbol": symbol, "score": float(symbol == held), "confidence": 1.0}
            for symbol in self.symbols
            if symbol in universe
        ]
        return pl.DataFrame(rows, schema=SIGNAL_SCHEMA)

    def _risk_on(self, asof: datetime, features: FeatureView) -> bool | None:
        """None when the trend cannot be known at `asof`."""
        wanted = [self._ma_feature, self._return_feature]
        rows = features.latest(asof).filter(
            (pl.col("symbol") == self.risk_on) & pl.col("feature_name").is_in(wanted)
        )
        # both values, from the same session
        if rows.height != len(wanted) or rows["date"].n_unique() != 1:
            return None
        if (asof.astimezone(_IST).date() - rows["date"][0]).days > MAX_STALE_DAYS:
            return None
        return bool((rows["value"] > 0).any())
