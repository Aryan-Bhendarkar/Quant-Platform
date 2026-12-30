"""PROTECTED. The locked holdout (CLAUDE.md rule 5, system spec §13).

`research_prices` is the only price loader research code may use. `open_once` is the only read of
the holdout: one look per candidate, recorded before any holdout row is read.

**The candidate is the strategy's name.** One look per name, ever: a change of parameters, code,
config or `holdout.start` does not buy another. A second name with the parameters of an opened one
is refused too. The code and config fingerprint looked at (`trials.code_version`) is recorded, and
it must be one that `qp validate` has passed.

The look is recorded twice: a marker file in the data folder (shared by every checkout, created
with O_EXCL) and a row in the trial ledger (committed to git). Either one refuses the next call.
Residual loopholes: a new name with changed parameters; deleting both records, or using another
data copy and a ledger without the row; editing this module; reading the Parquet files by path.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import polars as pl

from qp.data.store import scan_prices
from qp.validation import guard
from qp.validation.guard import HoldoutError, config_path, holdout_start

if TYPE_CHECKING:
    from qp.coverage import Coverage
    from qp.validation.backtest import BacktestRun
    from qp.validation.trials import Trial

__all__ = [
    "HoldoutError",
    "HoldoutResult",
    "config_path",
    "holdout_start",
    "open_once",
    "research_prices",
]

LOOKS = "holdout_looks"  # in the data folder: one marker file per candidate
_STATUS = "holdout"  # every ledger status of a look starts with this
_SERIES = ("EQ", "BE", "BZ")
_CARRY = timedelta(days=10)  # how far the action files and the TRI may stop short of the prices
_TRI_END = re.compile(r"to(\d{8})\.csv$")


def research_prices(data_dir: Path) -> pl.LazyFrame:
    """Every stored price row strictly before the holdout start, lazily.

    Takes no date or config argument on purpose: a caller cannot move the cap.
    """
    return scan_prices(data_dir).filter(pl.col("date") < guard.research_end())


@dataclass(frozen=True)
class HoldoutResult:
    """What one look showed. Summary numbers only, no prices."""

    strategy: str
    version: str
    run_id: str
    first: date  # the first holdout session in the curve
    last: date
    metrics: Mapping[str, float]
    benchmark: Mapping[str, float] | None  # Nifty 50 TRI over the same days


def _ledger_file() -> Path:
    from qp.validation import ledger  # noqa: PLC0415

    return ledger.REAL_FILE  # never an argument or a setting: that would buy a fresh look


def _marker(data_dir: Path, name: str) -> Path:
    return data_dir / LOOKS / f"{name}.json"


def _refuse_if_seen(
    name: str, params: Mapping[str, Any], rows: Sequence[Mapping[str, str]], where: str
) -> None:
    for row in rows:
        if not row["status"].startswith(_STATUS):
            continue
        seen = json.loads(row["params_json"])
        seen.pop("holdout_start", None)
        if row["strategy"] == name or seen == params:
            raise HoldoutError(
                f"{name}: the holdout was already opened for {row['strategy']!r} on "
                f"{row['timestamp_utc']} (version {row['strategy_version']}, {where}). "
                "One look per candidate"
            )


def _refuse_if_marked(name: str, params: Mapping[str, Any], data_dir: Path) -> None:
    for file in sorted((data_dir / LOOKS).glob("*.json")):
        try:
            seen = json.loads(file.read_text(encoding="utf-8"))["params"]
        except (OSError, ValueError, KeyError, TypeError):
            seen = None  # an unreadable marker still marks its own name
        if file.stem == name or seen == params:
            raise HoldoutError(
                f"{name}: the holdout was already opened ({file}). One look per candidate"
            )


def _claim(data_dir: Path, name: str, record: Mapping[str, Any]) -> Path:
    """Create the candidate's marker, or refuse. Atomic: of two callers, one gets it."""
    target = _marker(data_dir, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise HoldoutError(f"{name}: the holdout was already opened ({target})") from error
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(record, out)
        out.flush()
        os.fsync(out.fileno())
    return target


def _require_passed(name: str, version: str, rows: Sequence[Mapping[str, str]]) -> None:
    for row in rows:
        if (
            row["strategy"] == name
            and row["strategy_version"] == version
            and row["status"] == "completed"
            and row["passed"] == "true"
            and json.loads(row["params_json"]).get("capital") == "default"
        ):
            return
    raise HoldoutError(
        f"{name}: the ledger has no passing `qp validate` run (default capital) of this code and "
        f"config (version {version}). Only a frozen candidate that passed the gate is opened"
    )


def _newest_session(data_dir: Path, year: int) -> date:
    """The newest stored session. Reads the date column only: no price or return is seen."""
    file = data_dir / "prices_daily" / f"year={year}" / "prices.parquet"
    newest = pl.scan_parquet(file, hive_partitioning=False).select(pl.col("date").max())
    return newest.collect().item()  # type: ignore[no-any-return]


def _require_data(data_dir: Path, start: date) -> None:
    """Refuse, unspent, if the holdout is not there, or the corporate-action files or the TRI
    stop more than `_CARRY` before the newest stored session. Reads no price."""
    from qp.data import corporate_actions  # noqa: PLC0415

    years = [int(part.name.removeprefix("year=")) for part in data_dir.glob("prices_daily/year=*")]
    if not years or max(years) < start.year:
        raise HoldoutError(f"{data_dir}: no price file for {start.year} or later; nothing to open")
    newest = _newest_session(data_dir, max(years))
    try:
        filed: list[date] = corporate_actions.read_nse_files(data_dir)["ex_date"].to_list()
    except (corporate_actions.ActionsError, OSError) as error:
        raise HoldoutError(f"{data_dir}: no usable corporate-action files ({error})") from error
    ends_on = max(filed, default=date.min)
    if ends_on < newest - _CARRY:
        raise HoldoutError(
            f"{data_dir}: the corporate-action files end on {ends_on} and the prices on {newest}; "
            "a split would be missed. Import newer files first"
        )
    ends = [
        datetime.strptime(found.group(1), "%d%m%Y").date()  # noqa: DTZ007 (a calendar date)
        for file in data_dir.glob("raw/index_history/NIFTY_50/TR/*.csv")
        if (found := _TRI_END.search(file.name))
    ]
    if not ends or max(ends) < max(start, newest - _CARRY):
        raise HoldoutError(f"{data_dir}: the Nifty 50 TRI files do not reach {newest}")


def _actions(data_dir: Path, history: pl.DataFrame | None) -> pl.DataFrame:
    """The action table rebuilt from the filed and hand-recorded rows against the prices this run
    may see. The stored table is not used: `qp data actions` checks recorded rows against research
    prices only, so it rejects every one in the holdout."""
    from qp.data import corporate_actions as ca  # noqa: PLC0415

    raw = pl.concat([ca.read_nse_files(data_dir), ca.read_recorded()])
    closes = research_prices(data_dir).select("date", "symbol", "series", "close").collect()
    table = ca.build_actions(raw, history, closes).frame
    return table.filter(pl.col("ex_date") < guard.research_end())


def _require_splits(
    name: str,
    raw: pl.DataFrame,
    actions: pl.DataFrame,
    history: pl.DataFrame | None,
    etfs: Sequence[str],
) -> None:
    """Inside the look: give no result rather than one with a split left out."""
    from qp.data import corporate_actions as ca  # noqa: PLC0415
    from qp.data import quality  # noqa: PLC0415

    start = holdout_start()
    newest = raw["date"].max()
    rejected = actions.filter(
        (pl.col("source") == ca.RECORDED_FILE.name)
        & (pl.col("status") == ca.REJECTED)
        & pl.col("reason").str.contains("not shown by the stored prices")
        & pl.col("ex_date").is_between(start, newest)
        & pl.col("symbol").is_in(raw["symbol"].unique().implode())
    )
    if rejected.height:
        first = rejected.row(0, named=True)
        raise HoldoutError(
            f"{name}: the recorded action of {first['symbol']} on {first['ex_date']} is not shown "
            "by the prices; no result"
        )
    funds = raw.filter(pl.col("symbol").is_in(list(etfs)))
    jumps = quality.inferred_actions(
        quality.explain_moves(quality.big_moves(funds), actions, history)
    ).filter(pl.col("ex_date") >= start)
    if jumps.height:
        first = jumps.row(0, named=True)
        raise HoldoutError(
            f"{name}: {first['symbol']} looks split on {first['ex_date']} and no action says so; "
            "no result"
        )


def _run(name: str, data_dir: Path, coverage: Coverage) -> tuple[BacktestRun, pl.DataFrame]:
    """The strategy over everything `guard.research_end()` allows, and the benchmark. Features are
    computed in memory: nothing from the holdout is written to the shared stores."""
    from qp.cli import _delisted  # noqa: PLC0415
    from qp.data import liquidity_universe, sectors  # noqa: PLC0415
    from qp.data.corporate_actions import adjusted_prices, ex_dates  # noqa: PLC0415
    from qp.features.compute import compute_features  # noqa: PLC0415
    from qp.features.store import FeatureView  # noqa: PLC0415
    from qp.validation import backtest as bt  # noqa: PLC0415
    from qp.validation.benchmark import load_tri  # noqa: PLC0415

    history = pl.read_parquet(data_dir / "reference" / "security_master" / "symbol_history.parquet")
    prices = research_prices(data_dir).filter(pl.col("series").is_in(list(_SERIES)))
    sessions = prices.select("date").unique().collect()["date"].to_list()
    etfs = sorted(_allowed_etfs())
    universe = labels = None
    if name in bt._BASKETS:
        universe = liquidity_universe.build_table(data_dir, min(sessions), max(sessions))
        labels = sectors.load(data_dir, history)
    else:
        prices = prices.filter(pl.col("symbol").is_in(etfs))
    raw = prices.select(
        "date", "symbol", "series", "open", "high", "low", "close", "volume", "turnover"
    ).collect()
    spells = history if history.height else None
    actions = _actions(data_dir, spells)
    if guard.opened():
        _require_splits(name, raw, actions, spells, etfs)
    adjusted = adjusted_prices(raw, actions, max(sessions), spells, keep_key=True)
    if universe is not None:  # whole companies, so a renamed one keeps its history
        ids = universe["security_id"].drop_nulls().unique()
        names = universe["symbol"].unique()
        adjusted = adjusted.filter(
            pl.col("security_key").is_in(ids.implode())
            | pl.col("symbol").is_in(names.implode())
            | pl.col("symbol").is_in(etfs)
        )
    wanted = ["symbol", "date", "series", "adj_close", "turnover", "security_key", "price_break"]
    features = compute_features(
        adjusted.select([c for c in wanted if c in adjusted.columns]), sessions
    )
    data = bt.market_data(
        adjusted,
        FeatureView(features),
        sessions,
        universe=universe,
        delisted=_delisted(data_dir),
        merged=_delisted(data_dir, "merged"),
        ex_dates=ex_dates(actions, spells),
        sectors=labels,
    )
    run = bt.backtest(name, data, coverage=coverage, experiment=f"holdout {name}", ladder=False)
    return run, load_tri(data_dir)


def _allowed_etfs() -> list[str]:
    from pipelines.steps import allowed_etfs  # noqa: PLC0415

    return allowed_etfs()


def _numbers(curve: list[tuple[date, float]]) -> dict[str, float]:
    from qp.validation import gates  # noqa: PLC0415

    found = gates.metrics(curve)
    return {
        "sharpe": found.sharpe,
        "cagr": found.cagr,
        "total_return": found.total_return,
        "max_drawdown": found.max_drawdown,
    }


def _look(
    name: str, data_dir: Path, coverage: Coverage, start: date, trial: Trial
) -> HoldoutResult:
    """The look itself, already recorded. Loads the holdout only when `open_once` calls it."""
    from qp.validation.validate import _benchmark_curve  # noqa: PLC0415

    run, tri = _run(name, data_dir, coverage)
    before = [d for d, _ in run.equity if d < start]
    curve = [p for p in run.equity if not before or p[0] >= before[-1]]
    days = [d for d, _ in curve if d >= start]
    if not days:
        raise HoldoutError(f"{name}: the run holds no session on or after {start}")
    metrics = _numbers(curve)
    bench, note = _benchmark_curve(tri, [d for d, _ in curve])
    result = HoldoutResult(
        name,
        trial.version,
        trial.run_id,
        days[0],
        days[-1],
        metrics,
        None if bench is None else _numbers(bench),
    )
    trial.sharpe_wf, trial.max_dd = metrics["sharpe"], metrics["max_drawdown"]
    trial.finish(
        f"{_STATUS}_completed",
        notes=f"holdout {result.first} to {result.last} at capital {run.capital}; "
        + (note or f"Nifty 50 TRI {result.benchmark}"),
        metrics={"cagr": metrics["cagr"], "total_return": metrics["total_return"]},
        sheet=json.loads(json.dumps(asdict(result), default=str)),
    )
    return result


def open_once(strategy: str, data_dir: Path | None = None) -> HoldoutResult:
    """Owner only, and irreversible: run the frozen `strategy` over the locked holdout and record
    it. `data_dir` defaults to `$QP_DATA_DIR`.

    Everything that can be checked without the holdout is checked first, including a full run on the
    research data. A refusal or failure there spends nothing. From the moment the look is recorded
    it is spent, whether or not the run then finishes. Raises `HoldoutError` on a refusal."""
    from qp.coverage import require_full  # noqa: PLC0415
    from qp.data import liquidity_universe  # noqa: PLC0415
    from qp.strategies.base import load_strategy_config  # noqa: PLC0415
    from qp.validation import backtest as bt  # noqa: PLC0415
    from qp.validation import ledger, trials  # noqa: PLC0415

    if strategy not in bt.STRATEGIES:
        raise HoldoutError(f"unknown strategy {strategy!r}; known: {sorted(bt.STRATEGIES)}")
    if data_dir is None:
        value = os.environ.get("QP_DATA_DIR")
        if not value:
            raise HoldoutError("QP_DATA_DIR is not set")
        data_dir = Path(value)
    start = holdout_start()
    params = json.loads(json.dumps(dict(load_strategy_config(strategy).params), default=str))
    version = trials.code_version()
    file = _ledger_file()
    rows = ledger.read(file)
    _refuse_if_seen(strategy, params, rows, str(file))
    _refuse_if_marked(strategy, params, data_dir)
    _require_passed(strategy, version, rows)
    _require_data(data_dir, start)
    coverage = liquidity_universe.store_coverage(data_dir)
    require_full(coverage, f"holdout {strategy}")
    _run(strategy, data_dir, coverage)  # rehearsal, capped: a broken run must not cost the look
    log = trials.TrialLog(file, data_dir / "mlruns")

    marker = _claim(
        data_dir,
        strategy,
        {
            "params": params,
            "version": version,
            "holdout_start": str(start),
            "opened": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    try:
        trial = log.start(
            strategy,
            {**params, "holdout_start": str(start)},
            coverage.value,
            trials=2,  # the rehearsal and the look
            status=_STATUS,
            check=lambda earlier: _refuse_if_seen(strategy, params, earlier, str(file)),
        )
    except BaseException:
        marker.unlink()  # nothing of the holdout has been read
        raise

    token = guard._LOOK.set(True)
    try:
        result = _look(strategy, data_dir, coverage, start, trial)
    except BaseException as error:
        trial.finish(f"{_STATUS}_crashed", notes=f"{type(error).__name__}: {error}"[:500])
        raise
    finally:
        guard._LOOK.reset(token)
    return result


guard._OPENERS.append(open_once.__code__)
