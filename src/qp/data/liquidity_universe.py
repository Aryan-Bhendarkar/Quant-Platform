"""The liquidity universe (P0-15, ADR 0014 section 7): the top n EQ securities by traded value.

A rules-based universe that needs no index list, so it exists for every year of price history,
including the years before official membership data (2015) and including companies that were later
delisted. At `asof` it holds the n securities with the highest **median daily traded value over
the 6 calendar months ending at `asof`**.

Point in time (CLAUDE.md rules 1, 2 and 5):

- only price rows with `date <= asof` are read; the security master is read through
  `history_as_of`, so a rename, a delisting or a link learned after `asof` is invisible;
- an `asof` on or after `holdout.start` is refused before any file is opened;
- each stored row carries `asof` (the ranking day, a session close) and `as_of` (the first day it
  is knowable, the day after), so a strategy trades it from the next session.

Choices:

- **Traded value** is the exchange's `turnover` (rupees); where it is missing or not positive, it
  falls back to `close * volume`. A day with no positive value is not a trading day.
- **Series EQ only.** The price store carries `series` for every year (2005 onward), so the filter
  works before 2011 too. A stock moved to trade-for-trade (series BE) drops out while it is
  there. That is deliberate: it is not freely tradable then.
- **MIN_TRADING_DAYS = 100.** A 6-month window has about 120 sessions. 100 is about 80 percent of
  them: enough that the median is not one burst of trading (a fresh IPO, a stock that was
  suspended), while a stock that traded on most days is not thrown out by a few holidays or
  circuit-limit halts.
- **Listed at `asof`:** the security traded in the last `LAST_TRADE_MAX_AGE_SESSIONS` sessions of
  the window. A stock that stopped trading months ago is not in the universe.
- **Key:** `security_id` where the master links the ticker (so a rename is one company), else the
  ticker itself. The 2005 master leaves a large share of traded value unlinked (17.67 percent on
  2005-01-03). Those names are kept, never dropped, and the share is reported in the result.
- **ETFs** are excluded: an ISIN starting `INF` is a fund unit (shares are `INE`). The two ETFs the
  platform may trade are in `config/risk_limits.yaml` and are not part of the equity universe.
  Where the ISIN is unknown (pre-2011 prices carry none and the master has none) an ETF cannot be
  told from a share and stays in; the real-data run reports what remains.
- **Ties** break by symbol, so the answer is deterministic.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from qp.coverage import Coverage
from qp.data.universe_membership import UniverseError, universe
from qp.validation.guard import research_end
from qp.validation.holdout import HoldoutError, holdout_start, research_prices

WINDOW_MONTHS = 6
MIN_TRADING_DAYS = 100  # see the module docstring
LAST_TRADE_MAX_AGE_SESSIONS = 10
ETF_ISIN_PREFIX = "INF"
EQ = "EQ"
TABLE_NAME = "liquid_universe.parquet"
DELISTED_SENTINELS = ("SATYAMCOMP", "RANBAXY", "HDFC", "ANDHRABANK", "SYNDIBANK", "ORIENTBANK")
SENTINEL_MIN_SILENCE = timedelta(days=30)  # a delisted name must have stopped trading this long ago
WINDOW_SLACK = timedelta(days=10)
PRICE_COLUMNS = ["date", "symbol", "series", "isin", "close", "volume", "turnover"]


class LiquidityError(Exception):
    """The universe cannot be built: locked holdout, missing data or bad arguments."""


def history_as_of(history: pl.DataFrame, day: date) -> pl.DataFrame:
    """Symbol spells as known at the close of `day` (the same rule as
    `security_master.history_as_of`, restated here because research code may not import the
    ingestion modules): spells not yet known are dropped, and an end on or after `day` is hidden."""
    return history.filter(pl.col("as_of") <= day).with_columns(
        pl.when(pl.col("valid_to") >= day)
        .then(None)
        .otherwise(pl.col("valid_to"))
        .alias("valid_to")
    )


@dataclass(frozen=True)
class LiquidUniverse:
    """The top n at `asof` and what is known about how trustworthy that list is."""

    frame: pl.DataFrame
    asof: date
    window_start: date  # exclusive: the window is (window_start, asof]
    n_requested: int
    n_candidates: int  # securities that passed every filter, before taking the top n
    unlinked_value_share: float  # share of candidates' traded value on tickers with no security_id
    unlinked_in_top: int
    etf_excluded: int
    window_complete: bool  # False when the price history starts inside the window
    coverage: Coverage


def window_start(asof: date) -> date:
    """The day `WINDOW_MONTHS` calendar months before `asof` (clamped to a real day). The window
    is the days after it, up to and including `asof`."""
    month_index = asof.year * 12 + asof.month - 1 - WINDOW_MONTHS
    year, month = divmod(month_index, 12)
    month += 1
    day = asof.day
    while True:
        try:
            return date(year, month, day)
        except ValueError:
            day -= 1


def _data_dir(data_dir: Path | None) -> Path:
    if data_dir is not None:
        return data_dir
    value = os.environ.get("QP_DATA_DIR")
    if not value:
        raise LiquidityError("QP_DATA_DIR is not set")
    return Path(value)


def _refuse_holdout(asof: date) -> None:
    try:
        locked = research_end()
    except HoldoutError as error:
        raise LiquidityError(f"cannot read the holdout start: {error}") from error
    if asof >= locked:
        raise LiquidityError(
            f"{asof} is in the locked holdout (holdout.start {locked} in config/validation.yaml): "
            "research must not load it (CLAUDE.md rule 5); pick an earlier asof"
        )


def load_window(data_dir: Path, asof: date) -> pl.DataFrame:
    """EQ price rows in the window ending at `asof`, and nothing later. Refuses the holdout."""
    _refuse_holdout(asof)
    start = window_start(asof)
    return (
        research_prices(data_dir)
        .filter((pl.col("date") > start) & (pl.col("date") <= asof) & (pl.col("series") == EQ))
        .select(PRICE_COLUMNS)
        .collect()
    )


def load_history(data_dir: Path) -> pl.DataFrame:
    file = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    if not file.exists():
        raise LiquidityError(f"no security master in {data_dir}: run `qp data security-master`")
    return pl.read_parquet(file)


def _link(eq: pl.DataFrame, history: pl.DataFrame, asof: date) -> pl.DataFrame:
    """Add `security_id` (null when no spell, or more than one, claims the ticker that day) and
    `known_isin` from the master as known at `asof`."""
    spells = history_as_of(history, asof).select(
        "security_id", "symbol", "isin", "valid_from", "valid_to"
    )
    keys = eq.select("symbol", "date").unique()
    joined = keys.join(spells, on="symbol", how="inner").filter(
        (pl.col("valid_from") <= pl.col("date"))
        & (pl.col("valid_to").is_null() | (pl.col("valid_to") >= pl.col("date")))
    )
    per_day = joined.group_by("symbol", "date").agg(
        pl.col("security_id").n_unique().alias("n_ids"),
        pl.col("security_id").first().alias("sid"),
        pl.col("isin").drop_nulls().first().alias("known_isin"),
    )
    per_day = per_day.with_columns(
        pl.when(pl.col("n_ids") == 1).then(pl.col("sid")).otherwise(None).alias("security_id")
    ).select("symbol", "date", "security_id", "known_isin")
    return eq.join(per_day, on=["symbol", "date"], how="left")


def liquid_from_prices(
    prices: pl.DataFrame,
    history: pl.DataFrame,
    asof: date,
    n: int,
    coverage: Coverage = Coverage.SURVIVOR_ONLY,
) -> LiquidUniverse:
    """The pure core: rank `prices` (any rows; later ones are ignored) as of `asof`.

    `coverage` is the caller's stamp for the price store; the safe default is survivor-only."""
    if n < 1:
        raise LiquidityError(f"n must be at least 1, got {n}")
    start = window_start(asof)
    value = (
        pl.when(pl.col("turnover") > 0)
        .then(pl.col("turnover"))
        .otherwise(pl.col("close") * pl.col("volume"))
    )
    eq = (
        prices.filter(
            (pl.col("series") == EQ) & (pl.col("date") > start) & (pl.col("date") <= asof)
        )
        .with_columns(value.alias("value"))
        .filter(pl.col("value") > 0)
    )
    linked = _link(eq, history, asof).with_columns(
        pl.coalesce("isin", "known_isin")
        .str.starts_with(ETF_ISIN_PREFIX)
        .fill_null(False)
        .alias("is_fund"),
        pl.coalesce("security_id", pl.concat_str(pl.lit("symbol:"), pl.col("symbol"))).alias("key"),
    )
    sessions = linked["date"].unique().sort()
    recent = (
        sessions[max(0, sessions.len() - LAST_TRADE_MAX_AGE_SESSIONS)] if sessions.len() else asof
    )
    complete = bool(sessions.len()) and sessions[0] <= start + WINDOW_SLACK

    daily = (
        linked.sort("date", "symbol")
        .group_by("key", "date", maintain_order=True)
        .agg(
            pl.col("value").sum(),
            pl.col("symbol").last(),
            pl.col("security_id").first(),
            pl.col("is_fund").any(),
        )
    )
    per_key = daily.group_by("key").agg(
        pl.col("value").median().alias("median_traded_value"),
        pl.col("value").sum().alias("total_value"),
        pl.len().alias("trading_days"),
        pl.col("date").max().alias("last_date"),
        pl.col("symbol").sort_by("date").last().alias("symbol"),
        pl.col("security_id").first().alias("security_id"),
        pl.col("is_fund").any().alias("is_fund"),
    )
    equities = per_key.filter(~pl.col("is_fund"))
    etf_excluded = per_key.height - equities.height
    candidates = equities.filter(
        (pl.col("trading_days") >= MIN_TRADING_DAYS) & (pl.col("last_date") >= recent)
    )
    total = float(candidates["total_value"].sum()) if candidates.height else 0.0
    unlinked = float(candidates.filter(pl.col("security_id").is_null())["total_value"].sum())
    top = (
        candidates.sort(["median_traded_value", "symbol"], descending=[True, False])
        .head(n)
        .with_row_index("rank", offset=1)
        .with_columns(
            pl.col("rank").cast(pl.Int64),
            pl.lit(asof).alias("asof"),
            pl.lit(asof + timedelta(days=1)).alias("as_of"),
            pl.lit(coverage.value).alias("coverage"),
        )
        .select(
            "asof",
            "as_of",
            "rank",
            "security_id",
            "symbol",
            "median_traded_value",
            "trading_days",
            "coverage",
        )
    )
    return LiquidUniverse(
        frame=top,
        asof=asof,
        window_start=start,
        n_requested=n,
        n_candidates=candidates.height,
        unlinked_value_share=unlinked / total if total else 0.0,
        unlinked_in_top=top.filter(pl.col("security_id").is_null()).height,
        etf_excluded=etf_excluded,
        window_complete=complete,
        coverage=coverage,
    )


def assess_coverage(last_trade: Mapping[str, date], data_last: date) -> Coverage:
    """`full` only if every ADR 0014 section 3 sentinel (companies known to have been delisted) is
    in the store and stopped trading well before the data ends. `last_trade` maps symbol to the
    last day the store holds it. A name still printing at the end of the data was not delisted
    there, so it proves nothing."""
    for symbol in DELISTED_SENTINELS:
        last = last_trade.get(symbol)
        if last is None or last > data_last - SENTINEL_MIN_SILENCE:
            return Coverage.SURVIVOR_ONLY
    return Coverage.FULL


def store_coverage(data_dir: Path) -> Coverage:
    """Stamp the price store (rows before the holdout only)."""
    before = research_prices(data_dir)
    last = before.select(pl.col("date").max()).collect()["date"][0]
    if last is None:
        return Coverage.SURVIVOR_ONLY
    held = (
        before.filter(pl.col("symbol").is_in(list(DELISTED_SENTINELS)))
        .group_by("symbol")
        .agg(pl.col("date").max().alias("last"))
        .collect()
    )
    return assess_coverage(dict(zip(held["symbol"], held["last"], strict=True)), last)


def liquid(
    n: int = 200,
    *,
    asof: date,
    data_dir: Path | None = None,
    coverage: Coverage | None = None,
) -> LiquidUniverse:
    """The top `n` EQ securities by 6-month median traded value at `asof` (read from the store
    under `data_dir`, default `$QP_DATA_DIR`). Refuses an `asof` in the locked holdout."""
    _refuse_holdout(asof)
    folder = _data_dir(data_dir)
    prices = load_window(folder, asof)
    stamp = coverage if coverage is not None else store_coverage(folder)
    return liquid_from_prices(prices, load_history(folder), asof, n, stamp)


# --- the monthly table --------------------------------------------------------------------------


def month_ends(days: Sequence[date], first: date, last: date) -> list[date]:
    """The last session of each calendar month in [first, last] whose calendar month has ended by
    `last`. `days` is the sessions seen in the data."""
    best: dict[tuple[int, int], date] = {}
    for day in days:
        if first <= day <= last:
            best[(day.year, day.month)] = max(day, best.get((day.year, day.month), day))
    ends = []
    for (year, month), day in sorted(best.items()):
        next_month = date(year + month // 12, month % 12 + 1, 1)
        if next_month - timedelta(days=1) <= last:
            ends.append(day)
    return ends


def build_table(data_dir: Path, first: date, last: date, n: int = 200) -> pl.DataFrame:
    """One universe per month-end between `first` and `last` (both before the holdout)."""
    _refuse_holdout(last)
    history = load_history(data_dir)
    stamp = store_coverage(data_dir)
    prices = (
        research_prices(data_dir)
        .filter(
            (pl.col("date") > window_start(first))
            & (pl.col("date") <= last)
            & (pl.col("series") == EQ)
        )
        .select(PRICE_COLUMNS)
        .collect()
    )
    days = prices["date"].unique().sort().to_list()
    frames = [
        liquid_from_prices(prices, history, day, n, stamp).frame
        for day in month_ends(days, first, last)
    ]
    return pl.concat(frames) if frames else pl.DataFrame()


def write_table(table: pl.DataFrame, data_dir: Path) -> Path:
    """Replace `reference/liquid_universe.parquet`. Research reads that file, so it never holds a
    holdout row, and an empty build never replaces a good table."""
    if table.is_empty():
        raise LiquidityError("the table is empty; the stored one is left as it is")
    _refuse_holdout(table.select(pl.col("asof").max()).item())
    folder = data_dir / "reference"
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / f"{TABLE_NAME}.tmp"
    table.write_parquet(temporary)
    os.replace(temporary, folder / TABLE_NAME)
    return folder / TABLE_NAME


def build_and_write(data_dir: Path, n: int = 200) -> tuple[pl.DataFrame, Path]:
    """The monthly table over every stored day before the holdout, written to `data_dir`."""
    first, last = (
        research_prices(data_dir)
        .select(pl.col("date").min().alias("first"), pl.col("date").max().alias("last"))
        .collect()
        .row(0)
    )
    if first is None:
        raise LiquidityError(f"no price rows before the holdout in {data_dir}")
    table = build_table(data_dir, first, last, n)
    return table, write_table(table, data_dir)


# --- the cross-check against official index membership ------------------------------------------


def overlap(ours: Sequence[str], official: Sequence[str]) -> int:
    return len(set(ours) & set(official))


def cross_check(
    data_dir: Path,
    years: Sequence[int] = tuple(range(2015, 2027)),
    indices: Sequence[str] = ("NIFTY_50", "NIFTY_100", "NIFTY_200", "NIFTY_500"),
) -> pl.DataFrame:
    """Per year (asof = 31 December), how much of each official index our top-k holds, with k the
    index's own size that day. `overlap_share` = overlap / k.

    A year inside the holdout is reported as `holdout_locked` (not computed), and an index the
    membership table does not hold as `index_not_held` (NIFTY_200 is not in the marketcalls
    data)."""
    locked = holdout_start()
    history = load_history(data_dir)
    stamp = store_coverage(data_dir)
    out: list[dict[str, object]] = []
    for year in years:
        asof = date(year, 12, 31)
        for index in indices:
            row: dict[str, object] = {
                "year": year,
                "asof": asof,
                "index": index,
                "k": None,
                "overlap": None,
                "overlap_share": None,
                "status": "ok",
            }
            if asof >= locked:
                row["status"] = "holdout_locked"
            else:
                try:
                    members = universe(index, asof, data_dir=data_dir)
                except UniverseError as error:
                    # `universe` raises the same error type for a missing table, so only the two
                    # per-index cases become a status; anything else is a real failure
                    if "no membership data" in str(error):
                        row["status"] = "index_not_held"
                    elif "dataset" in str(error):
                        row["status"] = "outside_coverage"
                    else:
                        raise
                else:
                    top = liquid_from_prices(
                        load_window(data_dir, asof), history, asof, max(len(members), 1), stamp
                    )
                    count = overlap(top.frame["symbol"].to_list(), members)
                    row["k"] = len(members)
                    row["overlap"] = count
                    row["overlap_share"] = count / len(members) if members else None
            out.append(row)
    return pl.DataFrame(
        out,
        schema={
            "year": pl.Int64,
            "asof": pl.Date,
            "index": pl.String,
            "k": pl.Int64,
            "overlap": pl.Int64,
            "overlap_share": pl.Float64,
            "status": pl.String,
        },
    )
