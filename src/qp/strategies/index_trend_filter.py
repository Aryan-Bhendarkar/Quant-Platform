"""Index trend filter (system spec §4): hold the Nifty 50 ETF while it is above its 200-day
moving average OR its 12-month return is positive; otherwise hold the liquid ETF.

The trend is read from the risk-on ETF's own features (`ma200_dist`, `ret_<lookback>m`). Both
comparisons are strict: exactly on the average with a zero return is risk-off.

Output: one row for each of the two ETFs that is in `universe`; `score` 1.0 for the one to hold and
0.0 for the other, `confidence` 1.0 (a fixed rule). No rows means the trend is unknown: warm-up, no
data, a value that is not finite, features older than `MAX_STALE_DAYS`, or a suspicious jump.

Suspicious jump: the features are built from adjusted prices, so a split that is not in the applied
corporate actions looks like a crash and corrupts the signal for up to a year. A one-day move of
either ETF beyond `MAX_DAILY_LOG_MOVE` inside the signal's window therefore gives no view. It is
read from the stored features and not from the corporate-action table: a `FeatureView` is all a
strategy may see, it is point in time, and the jump is gone from it once the split is applied and
the features are rebuilt.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from qp.features.compute import MONTH
from qp.features.store import FeatureView
from qp.strategies.base import SIGNAL_SCHEMA, Role, StrategyConfigError, load_strategy_config

NAME = "index_trend_filter"
# Calendar days. NSE is never shut this long, so older features mean the data is not up to date.
MAX_STALE_DAYS = 10
# Natural log of close over previous close: -26% or +35%. Above any real day of an index ETF (NSE
# halts at a 20% index move), below every ratio `qp.data.quality` infers a split from (1:2 is 0.69).
# Not caught: a bonus of 1:3 or smaller, which moves the price by less than this.
MAX_DAILY_LOG_MOVE = 0.30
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
            # the daily returns behind a signal: an average of n closes spans n - 1 of them
            self._window = max(params["ma_days"] - 1, params["lookback_months"] * MONTH)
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
        rows = features.latest(asof, symbols=[self.risk_on], feature_names=wanted)
        # both values, from the same session
        if rows.height != len(wanted) or rows["date"].n_unique() != 1:
            return None
        if (asof.astimezone(_IST).date() - rows["date"][0]).days > MAX_STALE_DAYS:
            return None
        if not rows["value"].is_finite().fill_null(False).all():
            return None
        if self._has_jump(asof, features, rows["date"][0]):
            return None
        return bool((rows["value"] > 0).any())

    def _has_jump(self, asof: datetime, features: FeatureView, session: date) -> bool:
        """Whether either ETF has a suspicious jump in the window that ends on `session`. True too
        when the risk-on ETF's window cannot be checked.

        Daily returns are not stored. The day-to-day change of the log 1-month return is today's
        return minus the one `MONTH` sessions ago, so a jump shows on its own day and again, with
        the opposite sign, `MONTH` sessions later. That echo is dropped by adding back the change it
        repeats. At the start of a history only the echo is visible, and it counts as the jump.
        """
        change = pl.col("log").diff().over("symbol")
        repeated = pl.col("change").shift(MONTH).over("symbol").fill_null(0.0)
        moves = (
            features.at(asof, symbols=self.symbols, feature_names=["ret_1m"])
            .sort("symbol", "date")
            # NaN compares as larger than any number, so a value that is not finite is a jump
            .with_columns(pl.col("value").fill_null(float("nan")).log1p().alias("log"))
            .with_columns(change.alias("change"))
            .with_columns(
                (
                    (pl.col("change").abs() > MAX_DAILY_LOG_MOVE)
                    & ((pl.col("change") + repeated).abs() > MAX_DAILY_LOG_MOVE)
                ).alias("jump")
            )
        )
        dates = moves.filter(pl.col("symbol") == self.risk_on)["date"]
        # the first `MONTH` sessions of a history have no 1-month return
        if dates.len() <= self._window - MONTH or dates[-1] != session:
            return True
        start = dates[-min(self._window, dates.len())]
        return bool(moves.filter(pl.col("date") >= start)["jump"].any())
