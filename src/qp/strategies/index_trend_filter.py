"""Index trend filter (system spec §4): hold the Nifty 50 ETF while it is above its 200-day
moving average OR its 12-month return is positive; otherwise hold the liquid ETF.

The trend is read from the risk-on ETF's own features (`ma200_dist`, `ret_<lookback>m`). Both
comparisons are strict: exactly on the average with a zero return is risk-off.

Output: one row for each of the two ETFs that is in `universe`; `score` 1.0 for the one to hold and
0.0 for the other, `confidence` 1.0 (a fixed rule). No rows means the trend is unknown: warm-up, no
data, a value that is not finite, features older than `MAX_STALE_DAYS` or than the newest session
stored, or a suspicious jump. `evaluate` names which (`NoViewReason`), and it is logged.

Suspicious jump: the features are built from adjusted prices, so a split that is not in the applied
corporate actions looks like a crash and corrupts the signal for up to a year. A one-day move of
either ETF beyond `MAX_DAILY_LOG_MOVE` inside the signal's window therefore gives no view. So does a
hole in its 1-month return: the store leaves price features out over a clean split-like jump and
over missing sessions. Both are read from the stored features and not from the corporate-action
table: a `FeatureView` is all a strategy may see, it is point in time, and the jump is gone from it
once the split is applied and the features are rebuilt.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from qp.features.compute import MONTH, missing_allowed
from qp.features.store import FeatureView
from qp.strategies.base import (
    SIGNAL_SCHEMA,
    NoView,
    NoViewReason,
    Role,
    StrategyConfigError,
    StrategyResult,
    load_strategy_config,
    log_no_view,
)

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
        return self.evaluate(asof, universe, features).signals

    def evaluate(
        self, asof: datetime, universe: list[str], features: FeatureView
    ) -> StrategyResult:
        return log_no_view(self.name, asof, self.read(asof, universe, features))

    def read(self, asof: datetime, universe: list[str], features: FeatureView) -> StrategyResult:
        """`evaluate` without the log line, for a strategy that uses this one and logs itself."""
        risk_on = self._risk_on(asof, features)
        if isinstance(risk_on, NoView):
            return StrategyResult(pl.DataFrame(schema=SIGNAL_SCHEMA), risk_on)
        held = self.risk_on if risk_on else self.risk_off
        rows = [
            {"symbol": symbol, "score": float(symbol == held), "confidence": 1.0}
            for symbol in self.symbols
            if symbol in universe
        ]
        if not rows:
            return StrategyResult.none(
                NoViewReason.ETF_NOT_IN_UNIVERSE,
                f"neither {self.risk_on} nor {self.risk_off} is in the universe",
            )
        return StrategyResult(pl.DataFrame(rows, schema=SIGNAL_SCHEMA))

    def _risk_on(self, asof: datetime, features: FeatureView) -> bool | NoView:
        """A `NoView` when the trend cannot be known at `asof`."""
        wanted = [self._ma_feature, self._return_feature]
        rows = features.latest(asof, symbols=[self.risk_on], feature_names=wanted)
        # both values, from the same session
        if rows.height != len(wanted) or rows["date"].n_unique() != 1:
            return self._missing(asof, features, wanted)
        session = rows["date"][0]
        if (asof.astimezone(_IST).date() - session).days > MAX_STALE_DAYS:
            return NoView(NoViewReason.STALE_FEATURES, f"newest session {session}")
        if not rows.select(_finite("value").all()).item():
            return NoView(NoViewReason.VALUE_NOT_FINITE, f"session {session}")
        if jump := self._jump(asof, features, session):
            return jump
        return bool((rows["value"] > 0).any())

    def _missing(self, asof: datetime, features: FeatureView, wanted: list[str]) -> NoView:
        """Why the newest session lacks `wanted`: never there yet, or there before and gone."""
        lacks = f"{self.risk_on} lacks {' or '.join(wanted)} on the newest session"
        seen = (
            features.at(asof, symbols=[self.risk_on], feature_names=wanted)
            .group_by("date")
            .len()
            .filter(pl.col("len") == len(wanted))["date"]
            .max()
        )
        if seen is None:
            return NoView(
                NoViewReason.NO_INDEX_FEATURES, f"{lacks} and never had both: warm-up or no data"
            )
        return NoView(
            NoViewReason.INDEX_FEATURES_MISSING,
            f"{lacks}, last had them on {seen!s}: no row, or left out over a gap or a split",
        )

    def _jump(self, asof: datetime, features: FeatureView, session: date) -> NoView | None:
        """A suspicious jump of either ETF in the window that ends on `session`. Not None too when
        that cannot be checked, or when `session` is not the newest one either ETF has.

        Daily returns are not stored. The day-to-day change of the log 1-month return is today's
        return minus the one `MONTH` sessions ago, so a jump shows on its own day and again, with
        the opposite sign, `MONTH` sessions later. That echo is dropped by adding back the change it
        repeats. An echo whose jump was not visible counts as the jump.

        The store leaves out the 1-month return over a clean split-like jump and over missing
        sessions, so a hole in it is a jump too. `adv_20d` is still stored then, so it shows the
        sessions. The last `MONTH` sessions of a hole still look back over its cause: the newest
        cause is `MONTH - 1` sessions before the end of the hole, or at its start if it is shorter.
        """
        names = ["ret_1m", "adv_20d", self._ma_feature, self._return_feature]
        # polars orders NaN above every number, so a return of -100% or less is a jump as well
        value = pl.col("value").filter((pl.col("feature_name") == "ret_1m") & _finite("value"))
        rows = (
            features.at(asof, symbols=self.symbols, feature_names=names)
            .group_by("symbol", "date")
            .agg(value.first().log1p().alias("log"))
            .sort("symbol", "date")
            .with_columns(
                pl.col("log").diff().over("symbol").alias("change"),
                # the first `MONTH` sessions of a history have no 1-month return
                (
                    pl.col("log").is_null()
                    & (
                        (pl.col("log").is_not_null().cum_sum().over("symbol") > 0)
                        | (pl.int_range(pl.len()).over("symbol") >= MONTH)
                    )
                ).alias("hole"),
            )
        )
        repeated = pl.col("change").shift(MONTH).over("symbol").fill_null(0.0)
        hole_before = pl.col("hole").shift(1).over("symbol").fill_null(False)
        hole_after = pl.col("hole").shift(1 - MONTH).over("symbol").fill_null(False)
        jumps = rows.filter(
            (
                (pl.col("change").abs() > MAX_DAILY_LOG_MOVE)
                & ((pl.col("change") + repeated).abs() > MAX_DAILY_LOG_MOVE)
            )
            | (pl.col("hole") & (~hole_before | hole_after))
            | (pl.col("date").diff().over("symbol") > timedelta(days=MAX_STALE_DAYS))
        )
        dates = rows.filter(pl.col("symbol") == self.risk_on)["date"]
        if dates.len() <= self._window - MONTH:
            return NoView(NoViewReason.SHORT_HISTORY, f"{dates.len()} sessions to {session}")
        if session != rows["date"].max():
            return NoView(
                NoViewReason.INDEX_FEATURES_MISSING,
                f"{self.risk_on} ends {session}, the newest session is {rows['date'].max()!s}",
            )
        # after a jump over missing sessions the store has no row at all for about a month
        other = rows.filter(pl.col("symbol") == self.risk_off)["date"]
        if other.len() and (dates > other[-1]).sum() > missing_allowed(MONTH):
            return NoView(NoViewReason.RISK_OFF_GAP, f"{self.risk_off} ends {other[-1]}")
        start = dates[-min(self._window, dates.len())]
        inside = jumps.filter(pl.col("date") >= start)
        if inside.is_empty():
            return None
        last = inside.sort("date", "symbol").row(-1, named=True)
        return NoView(
            NoViewReason.SUSPICIOUS_JUMP,
            f"{last['symbol']} on {last['date']}, the newest one in the window from {start}",
        )


def _finite(column: str) -> pl.Expr:
    return pl.col(column).is_finite().fill_null(False)
