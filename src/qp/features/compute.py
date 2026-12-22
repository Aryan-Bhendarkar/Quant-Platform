"""Feature definitions: pure functions from an adjusted price frame to the feature table.

Input columns: `symbol`, `date`, `adj_close`, `turnover`, and optionally `security_key`. Windows
count a security's own stored rows (trading days), never calendar days; a window that is not full
gives no row (warm-up is absent, not filled). Every window looks backwards only, so a feature at D
uses closes up to D.

Windows run on `security_key` (the company, as `adjusted_prices(..., keep_key=True)` returns it),
so a renamed company's features continue across the rename; `symbol` stays the output label (the
name of the day). Without `security_key` the symbol is the key. If one company holds two symbols
on the same day (overlap), one row per (key, date) is kept: the one with the larger turnover
(then the larger symbol), so (symbol, date, feature_name) stays unique.

Returns are PRICE returns, by choice: splits and bonuses are adjusted (`adj_close`), dividends
are NOT (no `tr_close`). The momentum features are meant to read price momentum, and the
dividend factor needs a price on the ex-date that is not always known; total-return features
would be a new feature version.

Scale-free features only. `adj_close` comes from ONE call of `adjusted_prices`, which at a late
`asof` rescales earlier price LEVELS by later splits. A ratio of two closes of the same adjusted
series (returns, the 200-day MA distance) and the standard deviation of log returns do not depend
on that rescaling, so they are safe to store. We never store a price level or a volume level.
`adv_20d` uses `turnover`, the unadjusted rupee value traded that day (a rupee amount does not
change with a split, so it needs no adjustment and cannot be contaminated by later actions).

as_of convention ("known after"): the feature of date D uses D's official close, known after
16:30 IST, so `as_of = D 16:30 IST` (11:00 UTC), stored as a UTC timestamp. The decision is taken
before the next open and trades there (CLAUDE.md rule 1). `FeatureView.at` documents how a query
time maps onto this.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta

import polars as pl

FEATURE_VERSION = "v1"
CLOSE_KNOWN = time(16, 30)  # IST: the official close is known after this
IST_OFFSET = timedelta(hours=5, minutes=30)
MONTH = 21  # trading days
TRADING_DAYS_A_YEAR = 252

_RET = {"1m": 21, "3m": 63, "6m": 126, "12m": 252}
FEATURE_NAMES: tuple[str, ...] = (
    *(f"ret_{k}" for k in _RET),
    *(f"ret_{k}_skip1" for k in _RET if k != "1m"),
    "vol_20d",
    "vol_60d",
    "ma200_dist",
    "adv_20d",
)


def known_after(day: date) -> datetime:
    """The moment the close of `day` is knowable: 16:30 IST, as a UTC datetime."""
    return datetime.combine(day, CLOSE_KNOWN).replace(tzinfo=UTC) - IST_OFFSET


def compute_wide(adjusted: pl.DataFrame) -> pl.DataFrame:
    """One row per security and date, one column per feature (null in warm-up)."""
    keyed = adjusted.with_columns(
        (pl.col("security_key") if "security_key" in adjusted.columns else pl.col("symbol"))
        .cast(pl.String)
        .alias("_key")
    )
    frame = (
        keyed.select("_key", "symbol", "date", "adj_close", "turnover")
        .filter(pl.col("adj_close").is_not_null() & (pl.col("adj_close") > 0))
        .sort("_key", "date", "turnover", "symbol", descending=[False, False, True, True])
        .unique(subset=["_key", "date"], keep="first", maintain_order=True)
    )
    close = pl.col("adj_close")
    log_ret = (close / close.shift(1)).log().over("_key")
    ann = math.sqrt(TRADING_DAYS_A_YEAR)
    exprs: list[pl.Expr] = []
    for label, n in _RET.items():
        exprs.append((close / close.shift(n).over("_key") - 1).alias(f"ret_{label}"))
        if label != "1m":
            exprs.append(
                (close.shift(MONTH).over("_key") / close.shift(n).over("_key") - 1).alias(
                    f"ret_{label}_skip1"
                )
            )
    exprs += [
        (log_ret.rolling_std(20, min_samples=20).over("_key") * ann).alias("vol_20d"),
        (log_ret.rolling_std(60, min_samples=60).over("_key") * ann).alias("vol_60d"),
        (close / close.rolling_mean(200, min_samples=200).over("_key") - 1).alias("ma200_dist"),
        pl.col("turnover").rolling_mean(20, min_samples=20).over("_key").alias("adv_20d"),
    ]
    return frame.with_columns(exprs).select("symbol", "date", *FEATURE_NAMES)


def to_long(wide: pl.DataFrame) -> pl.DataFrame:
    """symbol, date, feature_name, value, version, as_of; null and non-finite values dropped."""
    as_of = (
        pl.col("date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
        + pl.duration(hours=CLOSE_KNOWN.hour, minutes=CLOSE_KNOWN.minute)
        - pl.duration(hours=5, minutes=30)
    )
    return (
        wide.unpivot(on=list(FEATURE_NAMES), index=["symbol", "date"], variable_name="feature_name")
        .filter(pl.col("value").is_finite())
        .with_columns(pl.lit(FEATURE_VERSION).alias("version"), as_of.alias("as_of"))
        .select("symbol", "date", "feature_name", "value", "version", "as_of")
        .sort("symbol", "date", "feature_name")
    )


def compute_features(adjusted: pl.DataFrame) -> pl.DataFrame:
    """The long feature table for an adjusted price frame."""
    return to_long(compute_wide(adjusted))
