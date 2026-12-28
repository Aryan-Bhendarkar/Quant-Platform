"""Feature definitions: pure functions from an adjusted price frame to the feature table.

Input columns: `symbol`, `date`, `adj_close`, `turnover`, and optionally `security_key` and
`series`. Windows count a security's own stored rows (trading days), never calendar days; a window
that is not full gives no row (warm-up is absent, not filled). Every window looks backwards only,
so a feature at D uses closes up to D.

Series: with a `series` column, every row given counts in the windows and only `EQ` days give
output rows. The build passes EQ, BE and BZ: a share moved to trade-for-trade (BE/BZ) still trades
every day, and dropping those days would stretch "12 months" over them.

Missing sessions: with `sessions` (every day the market traded), a window of n sessions that spans
more than `missing_allowed(n)` = n // 20 (at least 1) sessions on which the security has no row is
null: 1 for one month, ADV and 20-day vol, 3 for three months, 6 for six, 10 for the 200-day
average, 12 for twelve. Without `sessions` holes are not looked for; the build always passes them.

Unexplained jumps: a one-day move of the ADJUSTED close over 40 percent and within 5 percent of a
clean split or bonus ratio is most likely an action we do not have (WIPRO 2005-08-22). So is any
fall to less than `EXTREME_RATIO` (0.22) of the last close, or the mirror-image rise, whatever the
ratio: a split and a bonus together (ITC 2005-09-21, 1/15), a 100:1 ETF unit split, a demerger.
0.22 was set by looking at our 2005-2024 prices: it is a 5:1 split on a day the share rises 10
percent, and just under the deepest real one-day fall in them (SATYAMCOMP 2009-01-07, x0.225). A
grid of combined ratios was tried instead and dropped: at 5 percent it misses ITC and already hits
falls that look real (GTL 2011-06-20, COREEDUTEC 2013-02-25, both near 3/8). Combined actions
milder than 0.22 are NOT caught by the price move.

Listed demergers: a row marked `price_break` (`adjusted_prices`: the first trade from a demerger
ex-date in NSE's corporate-action files) is a jump whatever the move, since the holder got shares
the price no longer carries. A demerger in no filed row is caught only by the move, and so are
rights issues.

Every price window that crosses a jump is null; `adv_20d` is rupees traded and is kept. The first
rule is the `inferred` rule of `qp.data.quality` without its last condition: that spares a jump the
NEXT day reverses, which is not known at the close of the jump day, so the `inferred` rows of the
action table must not be used here. Point in time costs us the reversed jumps as well (bad prints,
and shares at 0.05 and 0.10 rupees), and any real halving or doubling in one day.

Windows run on `security_key` (the company, as `adjusted_prices(..., keep_key=True)` returns it),
so a renamed company's features continue across the rename; `symbol` stays the output label (the
name of the day). Without `security_key` the symbol is the key. If one company holds two symbols
on the same day (overlap), one row per (key, date) is kept: an EQ row before BE/BZ, then the one
with the larger turnover (then the larger symbol), so (symbol, date, feature_name) stays unique.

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
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta

import polars as pl

# v2: windows count BE/BZ days, and are null over missing sessions or an unexplained jump
# v3: a fall below EXTREME_RATIO is a jump as well
# v4: so is a demerger listed by NSE
FEATURE_VERSION = "v4"
CLOSE_KNOWN = time(16, 30)  # IST: the official close is known after this
IST_OFFSET = timedelta(hours=5, minutes=30)
MONTH = 21  # trading days
TRADING_DAYS_A_YEAR = 252
SESSIONS_PER_MISSING = 20  # one missing session is allowed per 20 in the window
# restated from qp.data.quality, which feature code may not import (a test pins them to it)
MOVE_THRESHOLD = 0.40
CLEAN_TOLERANCE = 0.05
_CLEAN_DROPS = (1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 8, 1 / 10, 1 / 20, 2 / 5)
CLEAN_RATIOS = (*_CLEAN_DROPS, *(1 / f for f in _CLEAN_DROPS))
EXTREME_RATIO = 0.22  # a deeper one-day fall is an action, whatever the ratio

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


def missing_allowed(window: int) -> int:
    """Sessions without a row that a window of `window` sessions may span and still be used."""
    return max(1, window // SESSIONS_PER_MISSING)


def _is_jump(ratio: pl.Expr) -> pl.Expr:
    """A one-day move that looks like a split or bonus nobody told us about (module docstring)."""
    clean = pl.any_horizontal(*[(ratio / c - 1).abs() <= CLEAN_TOLERANCE for c in CLEAN_RATIOS])
    extreme = (ratio < EXTREME_RATIO) | (ratio > 1 / EXTREME_RATIO)
    return (((ratio - 1).abs() > MOVE_THRESHOLD) & clean) | extreme


def compute_wide(
    adjusted: pl.DataFrame,
    sessions: Iterable[date] | None = None,
    windows: Mapping[str, int] | None = None,
) -> pl.DataFrame:
    """One row per security and (EQ) date, one column per feature (null in warm-up, and where the
    window spans too many missing `sessions` or an unexplained jump).

    `windows` is for the parameter perturbation of the validation harness only: it overrides the
    length, in sessions, of `ret_<m>`, `ret_<m>_skip1`, `ma200_dist` or (key `skip`) the skipped
    month, while the column keeps its name. A stored table is never built with it."""
    windows = windows or {}
    keyed = adjusted.with_columns(
        (pl.col("security_key") if "security_key" in adjusted.columns else pl.col("symbol"))
        .cast(pl.String)
        .alias("_key"),
        (pl.col("series") == "EQ" if "series" in adjusted.columns else pl.lit(True)).alias("_eq"),
        (pl.col("price_break") if "price_break" in adjusted.columns else pl.lit(False)).alias(
            "_break"
        ),
    )
    frame = (
        keyed.select("_key", "symbol", "date", "adj_close", "turnover", "_eq", "_break")
        .filter(pl.col("adj_close").is_not_null() & (pl.col("adj_close") > 0))
        .sort(
            "_key", "date", "_eq", "turnover", "symbol", descending=[False, False, True, True, True]
        )
        .unique(subset=["_key", "date"], keep="first", maintain_order=True)
    )
    if sessions is None:
        frame = frame.with_columns(pl.lit(None, dtype=pl.Int64).alias("_session"))
    else:
        calendar = pl.DataFrame({"date": sorted(set(sessions))}, schema={"date": pl.Date})
        frame = frame.join(
            calendar.with_columns(pl.int_range(pl.len(), dtype=pl.Int64).alias("_session")),
            on="date",
            how="left",
            maintain_order="left",
        )
        if frame["_session"].null_count():
            raise ValueError("a price row is dated on a day that is not in `sessions`")
    close = pl.col("adj_close")
    frame = frame.with_columns(
        (_is_jump(close / close.shift(1).over("_key")).fill_null(False) | pl.col("_break"))
        .cast(pl.Int32)
        .cum_sum()
        .over("_key")
        .alias("_jumps")
    )

    def usable(window: int, back: int, end: int = 0, *, price: bool = True) -> pl.Expr:
        """Whether the window from `back` rows ago to `end` rows ago may be used. The holes are
        counted up to today: the skipped month has to be a month too."""
        missing = pl.col("_session") - pl.col("_session").shift(back).over("_key") - back
        ok = (missing <= missing_allowed(window)).fill_null(True)  # null: no sessions, or warm-up
        if price:
            jumps = pl.col("_jumps")
            ok &= jumps.shift(end).over("_key") == jumps.shift(back).over("_key")
        return ok

    log_ret = (close / close.shift(1)).log().over("_key")
    ann = math.sqrt(TRADING_DAYS_A_YEAR)
    exprs: list[pl.Expr] = []
    for label, n in _RET.items():
        m = windows.get(f"ret_{label}", n)
        ret = close / close.shift(m).over("_key") - 1
        exprs.append(pl.when(usable(m, m)).then(ret).alias(f"ret_{label}"))
        if label != "1m":
            m = windows.get(f"ret_{label}_skip1", n)
            gap = windows.get("skip", MONTH)
            skip = close.shift(gap).over("_key") / close.shift(m).over("_key") - 1
            exprs.append(pl.when(usable(m, m, gap)).then(skip).alias(f"ret_{label}_skip1"))
    for n in (20, 60):  # n returns: n + 1 closes
        vol = log_ret.rolling_std(n, min_samples=n).over("_key") * ann
        exprs.append(pl.when(usable(n, n)).then(vol).alias(f"vol_{n}d"))
    ma = windows.get("ma200_dist", 200)
    ma_dist = close / close.rolling_mean(ma, min_samples=ma).over("_key") - 1
    adv = pl.col("turnover").rolling_mean(20, min_samples=20).over("_key")
    exprs += [
        pl.when(usable(ma, ma - 1)).then(ma_dist).alias("ma200_dist"),
        pl.when(usable(20, 19, price=False)).then(adv).alias("adv_20d"),
    ]
    return frame.with_columns(exprs).filter("_eq").select("symbol", "date", *FEATURE_NAMES)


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


def compute_features(
    adjusted: pl.DataFrame,
    sessions: Iterable[date] | None = None,
    windows: Mapping[str, int] | None = None,
) -> pl.DataFrame:
    """The long feature table for an adjusted price frame (`windows`: see `compute_wide`)."""
    return to_long(compute_wide(adjusted, sessions, windows))
