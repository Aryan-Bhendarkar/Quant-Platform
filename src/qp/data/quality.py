"""Price-data quality checks (P0-05): duplicates, bad prices, missing sessions, big jumps.

Pure functions over frames: they load nothing, so this module reads no prices itself (the holdout
rule in tests/test_holdout.py). The CLI loads research prices, the NSE calendar and the
corporate-action table, and passes them in. The calendar's sessions are an argument for the same
reason: research code may not import `qp.data.calendar`.

A one-day move over 40 percent is **explained** when an applied split or bonus has its ex-date
between the previous traded day and that day and the move is within 40 percent of the action's
factor. A move that is not explained, is not an isolated spike (the next day reverses it) and
looks like a clean ratio (2:1, 5:1, 10:1, 1:1 bonus and so on) is **inferred**: it becomes a table
row with status `inferred`, is reported for the owner to confirm and is never applied.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

import polars as pl

MOVE_THRESHOLD = 0.40
EXPLAIN_TOLERANCE = 0.40
CLEAN_TOLERANCE = 0.05  # a jump within 5 percent of a clean ratio counts as that ratio
REVERSAL_TOLERANCE = 0.10
CLEAN_FACTORS = (1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 8, 1 / 10, 1 / 20, 2 / 5)
CANDIDATES = (*CLEAN_FACTORS, *(1 / f for f in CLEAN_FACTORS))
PRICE_FIELDS = ("open", "high", "low", "close")
KEY = ["date", "symbol", "series"]
# the corporate-action table's columns, restated: research code may not import qp.data modules
ACTION_COLUMNS = [
    "symbol", "company", "series", "kind", "ex_date", "factor", "amount", "ratio", "as_of",
    "source", "status", "reason", "purpose",
]  # fmt: skip


def duplicate_rows(prices: pl.DataFrame) -> pl.DataFrame:
    """Every row whose (date, symbol, series) appears more than once."""
    return prices.filter(pl.len().over(KEY) > 1).sort(KEY)


def bad_prices(prices: pl.DataFrame) -> pl.DataFrame:
    """Rows where a price field is zero, negative or missing (close missing counts too)."""
    fields = [name for name in PRICE_FIELDS if name in prices.columns]
    bad = pl.any_horizontal(*[pl.col(name) <= 0 for name in fields]) | pl.col("close").is_null()
    return prices.filter(bad.fill_null(True)).sort(KEY)


def missing_sessions(
    dates: Iterable[date], sessions: Iterable[date]
) -> tuple[list[date], list[date]]:
    """Sessions with no price rows, and price dates that are not sessions."""
    have, want = set(dates), set(sessions)
    return sorted(want - have), sorted(have - want)


def big_moves(prices: pl.DataFrame, threshold: float = MOVE_THRESHOLD) -> pl.DataFrame:
    """One-day close-to-close moves beyond `threshold`, on the symbol's own previous traded day.

    The exchange's `prev_close` is not used: NSE adjusts it on the ex-date, which would hide the
    very jump we look for."""
    daily = (
        prices.filter(pl.col("close") > 0)
        .sort(pl.col("series") != "EQ", maintain_order=True)
        .unique(subset=["symbol", "date"], keep="first")
        .sort("symbol", "date")
    )
    moves = daily.select(
        "symbol",
        "date",
        pl.col("date").shift(1).over("symbol").alias("prev_date"),
        pl.col("close").shift(1).over("symbol").alias("prev_close_row"),
        "close",
        (pl.col("close") / pl.col("close").shift(1).over("symbol")).alias("ratio"),
    ).with_columns(pl.col("ratio").shift(-1).over("symbol").alias("_next_close_ratio"))
    return (
        moves.filter(pl.col("ratio").is_not_null() & ((pl.col("ratio") - 1).abs() > threshold))
        .with_columns(pl.col("_next_close_ratio").alias("next_ratio"))
        .drop("_next_close_ratio")
    )


def _nearest(ratio: float) -> float | None:
    best = min(CANDIDATES, key=lambda c: abs(math.log(ratio / c)))
    return best if abs(ratio / best - 1) <= CLEAN_TOLERANCE else None


def _owners(history: pl.DataFrame | None) -> pl.DataFrame:
    """Symbols that belong to exactly one security in the master, with that security's id."""
    if history is None:
        return pl.DataFrame(schema={"symbol": pl.String, "_owner": pl.String})
    return (
        history.group_by("symbol")
        .agg(pl.col("security_id").n_unique().alias("n"), pl.col("security_id").first())
        .filter(pl.col("n") == 1)
        .select("symbol", pl.col("security_id").alias("_owner"))
    )


def explain_moves(
    moves: pl.DataFrame, actions: pl.DataFrame, history: pl.DataFrame | None = None
) -> pl.DataFrame:
    """Add `explained`, `action_factor`, `reversal` and `inferred_factor` to `moves`.

    NSE files every action under the company's latest symbol, so with the security master's
    `history` an action and a move meet through the company (security id) the symbol belongs to;
    a symbol that two companies have held is matched by the plain symbol only."""
    owners = _owners(history)
    applied = (
        actions.filter(
            (pl.col("status") == "applied")
            & pl.col("kind").is_in(["split", "bonus"])
            & pl.col("factor").is_not_null()
        )
        .join(owners, on="symbol", how="left")
        .select(pl.coalesce("_owner", "symbol").alias("_key"), "ex_date", "factor")
    )
    if moves.is_empty():
        return moves.with_columns(
            pl.lit(None, pl.Float64).alias("action_factor"),
            pl.lit(False).alias("explained"),
            pl.lit(False).alias("reversal"),
            pl.lit(None, pl.Float64).alias("inferred_factor"),
        )
    hit = (
        moves.select("symbol", "date", "prev_date")
        .join(owners, on="symbol", how="left")
        .with_columns(pl.coalesce("_owner", "symbol").alias("_key"))
        .join(applied, on="_key", how="inner")
        .filter((pl.col("ex_date") > pl.col("prev_date")) & (pl.col("ex_date") <= pl.col("date")))
        .group_by("symbol", "date")
        .agg(pl.col("factor").product().alias("action_factor"))
    )
    out = moves.join(hit, on=["symbol", "date"], how="left").with_columns(
        (
            pl.col("action_factor").is_not_null()
            & ((pl.col("ratio") / pl.col("action_factor") - 1).abs() <= EXPLAIN_TOLERANCE)
        ).alias("explained"),
        (
            pl.col("next_ratio").is_not_null()
            & ((pl.col("ratio") * pl.col("next_ratio") - 1).abs() <= REVERSAL_TOLERANCE)
        ).alias("reversal"),
    )
    inferred = [
        _nearest(r) if not (e or v) else None
        for r, e, v in zip(
            out["ratio"].to_list(),
            out["explained"].to_list(),
            out["reversal"].to_list(),
            strict=True,
        )
    ]
    return out.with_columns(pl.Series("inferred_factor", inferred, dtype=pl.Float64))


def inferred_actions(explained: pl.DataFrame) -> pl.DataFrame:
    """Table rows (status `inferred`) for the unexplained moves that look like a clean ratio."""
    rows = [
        {
            "symbol": r["symbol"],
            "company": "",
            "series": "",
            "kind": "split_or_bonus",
            "ex_date": r["date"],
            "factor": r["inferred_factor"],
            "amount": None,
            "ratio": f"{r['inferred_factor']:.4g}",
            "as_of": r["date"],
            "source": "inferred:price_jump",
            "status": "inferred",
            "reason": f"close moved {r['ratio']:.4f}x with no applied action",
            "purpose": "",
        }
        for r in explained.filter(pl.col("inferred_factor").is_not_null()).iter_rows(named=True)
    ]
    schema = {
        name: pl.Date
        if name in ("ex_date", "as_of")
        else pl.Float64
        if name in ("factor", "amount")
        else pl.String
        for name in ACTION_COLUMNS
    }
    return pl.DataFrame(rows, schema=schema)


@dataclass(frozen=True)
class Report:
    """What `check` found. `failures` lists every check that did not pass."""

    rows: int
    duplicates: int
    bad_prices: dict[str, int]
    missing_sessions: list[date]
    extra_dates: list[date]
    unverified_years: list[int]  # no holiday list: missing days cannot be certified
    moves: int
    explained: int
    unexplained: pl.DataFrame
    inferred: int

    @property
    def failures(self) -> list[str]:
        found = []
        if self.duplicates:
            found.append(f"{self.duplicates} duplicate rows")
        if any(self.bad_prices.values()):
            found.append(f"{sum(self.bad_prices.values())} zero, negative or missing prices")
        if self.missing_sessions:
            found.append(f"{len(self.missing_sessions)} sessions with no rows")
        if self.extra_dates:
            found.append(f"{len(self.extra_dates)} price dates that are not sessions")
        if self.unexplained.height:
            found.append(f"{self.unexplained.height} one-day moves over 40% with no applied action")
        return found


def run_checks(
    prices: pl.DataFrame,
    actions: pl.DataFrame,
    sessions: Iterable[date],
    unverified_years: list[int],
    history: pl.DataFrame | None = None,
) -> Report:
    """All checks over `prices` (research prices only: the caller loads them)."""
    fields = [name for name in PRICE_FIELDS if name in prices.columns]
    bad = {name: int(prices.filter(pl.col(name) <= 0).height) for name in fields}
    bad["close_missing"] = int(prices["close"].null_count())
    missing, extra = missing_sessions(prices["date"].unique().to_list(), sessions)
    covered = {y for y in prices["date"].dt.year().unique().to_list()} - set(unverified_years)
    extra = [d for d in extra if d.year in covered]
    missing = [d for d in missing if d.year in covered]
    explained = explain_moves(big_moves(prices), actions, history)
    unexplained = explained.filter(~pl.col("explained")).sort("date", "symbol")
    return Report(
        rows=prices.height,
        duplicates=duplicate_rows(prices).height,
        bad_prices=bad,
        missing_sessions=missing,
        extra_dates=extra,
        unverified_years=unverified_years,
        moves=explained.height,
        explained=int(explained["explained"].sum()),
        unexplained=unexplained,
        inferred=int(unexplained["inferred_factor"].is_not_null().sum()),
    )
