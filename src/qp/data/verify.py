"""Prove the imported history equals NSE's own files before any backtest uses it (P0-13, ADR 0014).

Three checks, each reported with counts:

* `build_plan` picks about 60 sessions for the owner to download by hand (official bhavcopy);
  `verify_files` then compares every EQ row of each downloaded file with the stored row.
* `verify_mcp` compares random symbol-months after 2021-12-09 with NSE's own MCP server.
* `delisted_check` shows the named delisted symbols are stored through their last session.

A source-year is `verified` only when official files cover it (see `verified_flags`); NSE MCP
agreement is recorded but can only veto, never grant. Nothing here fetches from nseindia.com.
"""

import json
import os
import random
import re
import zipfile
from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from qp.data.bhavcopy import SOURCE as OFFICIAL
from qp.data.bhavcopy import BhavcopyError, date_in_name, parse
from qp.data.nse_mcp import NseMcp, NseMcpError
from qp.data.third_party import compare

SEED = 20261213  # fixes the plan and the MCP sample: same data, same seed, same answer
VALIDATION_PATH = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"
DELISTED = ("SATYAMCOMP", "RANBAXY", "HDFC", "ANDHRABANK", "SYNDIBANK", "ORIENTBANK")
EVENT_COUNTS = (("split", 3), ("demerger", 2), ("merger", 2))
THIN_SESSION_SHARE = 0.5
WEEKEND_SESSIONS_RECENT = 10  # every special weekend session after MCP starts (7 stored)
WEEKEND_SESSIONS_OLDER = 1  # ...and one before it
SATURDAY = 5
MIN_PER_PERIOD = 4  # sessions planned inside each must-include period
MIN_DATES_THIRD_PARTY = 2  # official dates that must match before a third-party year is verified
MIN_QUARTERS_THIRD_PARTY = 2  # ...and they must fall in this many different quarters
UDIFF_FROM = date(2024, 7, 8)  # NSE's new "CM-UDiFF Common Bhavcopy Final" naming starts here
MCP_START = date(2021, 12, 9)  # NSE MCP serves roughly five years
MCP_MONTHS = 50
MIN_ROWS_IN_MONTH = 15  # skip near-empty symbol-months
MCP_MAX_FAILURES_IN_A_ROW = 10
EVENT_PATTERNS = {
    "split": re.compile(r"split|sub-division", re.IGNORECASE),
    "demerger": re.compile(r"demerger", re.IGNORECASE),
    "merger": re.compile(r"amalgamat|(?<!de)merger", re.IGNORECASE),
}
VERIFICATION_DIR = "verification"  # under `inbox/` (owner files) and `checks/` (results)


class UnverifiedError(Exception):
    """A source-year has not been verified against official files; it must not feed a backtest."""


@dataclass(frozen=True)
class PlannedDate:
    day: date
    reasons: tuple[str, ...]


# --- the plan ----------------------------------------------------------------------------------


def full_sessions(prices: pl.LazyFrame) -> list[date]:
    """Stored dates with at least half the median number of rows: a few special sessions
    (Sunday gold-ETF trading) hold only a handful of symbols and are not ordinary sessions."""
    counts = prices.group_by("date").len().collect()
    floor = counts["len"].median() * THIN_SESSION_SHARE  # type: ignore[operator]
    return sorted(counts.filter(pl.col("len") >= floor)["date"].to_list())


def must_include_periods(path: Path = VALIDATION_PATH) -> list[tuple[date, date]]:
    """The gate periods from `config/validation.yaml` (read only)."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    periods = []
    for text in raw["data"]["must_include_periods"]:
        start, end = str(text).split("/")
        periods.append((date.fromisoformat(start), date.fromisoformat(end)))
    return periods


def load_actions(data_dir: Path) -> pl.DataFrame:
    """Corporate-action ex-dates by kind (split, demerger, merger) from the owner's CSV files."""
    folder = data_dir / "raw" / "corporate_actions" / "equity"
    frames = []
    for file in sorted(folder.glob("*.csv")):
        raw = pl.read_csv(file, infer_schema=False, encoding="utf8-lossy")
        raw = raw.rename({c: c.strip().lstrip("\ufeff") for c in raw.columns})
        frames.append(raw.select("SYMBOL", "SERIES", "PURPOSE", "EX-DATE"))
    schema = {"symbol": pl.String, "kind": pl.String, "date": pl.Date}
    if not frames:
        return pl.DataFrame(schema=schema)
    rows = []
    for symbol, series, purpose, ex_date in pl.concat(frames).iter_rows():
        if series != "EQ" or not ex_date or ex_date == "-":
            continue
        for kind, pattern in EVENT_PATTERNS.items():
            if pattern.search(purpose or ""):
                try:
                    day = datetime.strptime(ex_date, "%d-%b-%Y").date()  # noqa: DTZ007
                except ValueError:
                    break
                rows.append({"symbol": symbol.strip(), "kind": kind, "date": day})
                break
    return pl.DataFrame(rows, schema=schema).unique().sort("date", "symbol", "kind")


def build_plan(
    prices: pl.LazyFrame,
    actions: pl.DataFrame,
    *,
    seed: int = SEED,
    periods: list[tuple[date, date]],
    delisted: tuple[str, ...] = DELISTED,
) -> list[PlannedDate]:
    """Pick sessions to verify: the last day of each delisted symbol, split/demerger/merger
    ex-dates, one random session per half-year, and enough inside each must-include
    period. Sessions already held from an official file are never planned."""
    held_officially = set(
        prices.filter(pl.col("source") == OFFICIAL).select("date").unique().collect()["date"]
    )
    sessions = sorted(set(full_sessions(prices)) - held_officially)
    session_set = set(sessions)
    rng = random.Random(seed)  # noqa: S311 (a fixed, reproducible sample, not security)
    chosen: dict[date, list[str]] = {}

    def add(day: date, reason: str) -> None:
        if day in session_set:
            chosen.setdefault(day, []).append(reason)

    last_days = (
        prices.filter(pl.col("symbol").is_in(list(delisted)) & (pl.col("series") == "EQ"))
        .group_by("symbol")
        .agg(pl.col("date").max())
        .collect()
    )
    for symbol, day in sorted(last_days.iter_rows()):
        add(day, f"last stored session of {symbol}")

    if not actions.is_empty():
        traded = (
            prices.filter(
                pl.col("series") == "EQ", pl.col("date").is_in(actions["date"].unique().to_list())
            )
            .select("symbol", "date")
            .unique()
            .collect()
        )
        usable = actions.join(traded, on=["symbol", "date"], how="semi")
        usable = usable.filter(pl.col("date").is_in(sessions))
        for kind, count in EVENT_COUNTS:
            events = sorted(usable.filter(pl.col("kind") == kind).iter_rows())
            events = [row for row in events if row[2] not in chosen]
            for symbol, _kind, day in rng.sample(events, min(count, len(events))):
                add(day, f"{kind} ex-date of {symbol}")

    weekend = [day for day in sessions if day.weekday() >= SATURDAY and day not in chosen]
    for recent, count in ((True, WEEKEND_SESSIONS_RECENT), (False, WEEKEND_SESSIONS_OLDER)):
        pool = [day for day in weekend if (day > MCP_START) == recent]
        for day in sorted(rng.sample(pool, min(count, len(pool)))):
            add(day, "special weekend session (NSE MCP omits some of these)")

    for year in sorted({day.year for day in sessions}):
        for half in (0, 1):  # one random session in each half-year: different quarters
            pool = [
                day
                for day in sessions
                if day.year == year and (day.month - 1) // 6 == half and day not in chosen
            ]
            if pool:
                add(rng.choice(pool), "random session in the year")

    for start, end in periods:
        inside = [day for day in sessions if start <= day <= end]
        planned = sum(1 for day in chosen if start <= day <= end)
        pool = [day for day in inside if day not in chosen]
        for day in sorted(rng.sample(pool, min(max(0, MIN_PER_PERIOD - planned), len(pool)))):
            add(day, f"inside must-include period {start}/{end}")

    return [PlannedDate(day, tuple(reasons)) for day, reasons in sorted(chosen.items())]


def file_name_for(day: date) -> str:
    """The file name NSE gives the day's bhavcopy archive."""
    if day >= UDIFF_FROM:
        return f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    return f"cm{day.strftime('%d%b%Y').upper()}bhav.csv.zip"


def write_plan(plan: list[PlannedDate], target: Path, *, seed: int, today: date) -> None:
    lines = [
        "# Owner downloads: verification files (P0-13)",
        "",
        f"Generated {today} by `qp data verify-plan`. {len(plan)} sessions, chosen with random "
        f"seed `{seed}`: the same stored data and seed always give the same list.",
        "",
        "Why these dates: the last stored session of each named delisted symbol; ex-dates of share"
        " splits, demergers and mergers; 2 random sessions in every year 2005 to 2026; and at "
        f"least {MIN_PER_PERIOD} sessions inside each of the three must-include periods of "
        "`config/validation.yaml`. Sessions we already hold from an official file are left out.",
        "",
        "## Where each file comes from",
        "",
        "Open nseindia.com, then **All Reports**, then **Archives**, then the **Capital Market** "
        "group, pick the date in the date box, and download **CM - Bhavcopy** (from 8 July 2024 "
        "the same report is called **CM-UDiFF Common Bhavcopy Final**). The same menu path as "
        "`docs/owner-downloads.md` section C. Download by hand, never by script.",
        "",
        "Save each file under the name NSE gives it, unzipped or zipped, into "
        "`A:\\qp-data\\inbox\\verification\\` (or `QP_DATA_DIR\\inbox\\verification\\`). "
        "The expected names are in the table. Then run `uv run qp data verify`.",
        "",
        "| # | Date | Weekday | Expected file name | Why |",
        "| --- | --- | --- | --- | --- |",
    ]
    for number, item in enumerate(plan, start=1):
        lines.append(
            f"| {number} | {item.day} | {item.day:%a} | `{file_name_for(item.day)}` | "
            f"{'; '.join(item.reasons)} |"
        )
    lines.append("")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")


# --- official files ----------------------------------------------------------------------------


def _stored_day(prices: pl.LazyFrame, day: date) -> pl.DataFrame:
    return prices.filter(pl.col("date") == day).collect()


def _clean(result: dict[str, Any]) -> bool:
    return not (
        result["price_mismatches"]
        or result["volume_mismatches"]
        or result["only_left"]
        or result["only_right"]
    )


def verify_files(prices: pl.LazyFrame, files: list[Path]) -> list[dict[str, Any]]:
    """Compare every EQ row of each official bhavcopy file with the stored rows for that day."""
    results: list[dict[str, Any]] = []
    for file in sorted(files):
        entry: dict[str, Any] = {"file": file.name, "date": None, "error": None}
        try:
            official = parse(file)
        except (BhavcopyError, OSError, zipfile.BadZipFile) as error:
            entry["error"] = str(error)
            results.append(entry)
            continue
        if official["date"].n_unique() != 1:
            entry["error"] = "more than one trade date"
            results.append(entry)
            continue
        day: date = official["date"][0]
        stored = _stored_day(prices, day)
        sources = sorted(stored["source"].unique().to_list())
        result = compare(
            stored.filter(pl.col("series") == "EQ"), official.filter(pl.col("series") == "EQ")
        )
        entry.update(date=day, sources=sources, clean=_clean(result) and result["eq_right"] > 0)
        entry.update(result)
        results.append(entry)
    return results


def official_files(data_dir: Path) -> list[Path]:
    """Official bhavcopy files we hold: the owner's verification downloads and the raw files
    behind rows already stored from official files."""
    found = []
    for folder in (data_dir / "inbox" / VERIFICATION_DIR, data_dir / "raw" / "bhavcopy"):
        if folder.exists():
            found += [p for p in folder.rglob("*") if p.is_file() and date_in_name(p.name)]
    seen: dict[date, Path] = {}
    for path in sorted(found):  # one file per day: the owner's download wins over a duplicate
        day = date_in_name(path.name)
        if day is not None and day not in seen:
            seen[day] = path
    return list(seen.values())


# --- NSE MCP -----------------------------------------------------------------------------------


def sample_symbol_months(
    prices: pl.LazyFrame, *, seed: int, count: int, last_full_month: tuple[int, int]
) -> list[tuple[str, int, int, date]]:
    """Random (symbol, year, month, last stored session of that symbol in the month), spread
    evenly over the years from 2022 on; only complete months, only symbols with enough rows."""
    first = (2022, 1)  # December 2021 starts before MCP does
    pool = (
        prices.filter(pl.col("series") == "EQ", pl.col("date") > MCP_START)
        .with_columns(pl.col("date").dt.year().alias("y"), pl.col("date").dt.month().alias("m"))
        .group_by("symbol", "y", "m")
        .agg(pl.len().alias("n"), pl.col("date").max().alias("end"))
        .filter(pl.col("n") >= MIN_ROWS_IN_MONTH)
        .collect()
    )
    rows = sorted(
        (s, y, m, e)
        for s, y, m, _n, e in pool.iter_rows()
        if (y, m) >= first and (y, m) <= last_full_month
    )
    years = sorted({row[1] for row in rows})
    rng = random.Random(seed)  # noqa: S311 (a fixed, reproducible sample, not security)
    picked: list[tuple[str, int, int, date]] = []
    for position, year in enumerate(years):
        share = count // len(years) + (1 if position < count % len(years) else 0)
        in_year = [row for row in rows if row[1] == year]
        picked += rng.sample(in_year, min(share, len(in_year)))
    return sorted(picked, key=lambda row: (row[1], row[2], row[0]))


def verify_mcp(
    prices: pl.LazyFrame, mcp: NseMcp, sample: list[tuple[str, int, int, date]]
) -> list[dict[str, Any]]:
    """For each symbol-month, compare stored EQ rows with NSE MCP `get_stock_history` (EQ only)."""
    results: list[dict[str, Any]] = []
    failures = 0
    for symbol, year, month, end in sample:
        first = date(year, month, 1)
        last = date(year, month, monthrange(year, month)[1])
        entry: dict[str, Any] = {"symbol": symbol, "year": year, "month": month, "error": None}
        if failures >= MCP_MAX_FAILURES_IN_A_ROW:
            entry["error"] = "skipped: too many failures in a row"
            results.append(entry)
            continue
        try:
            history = mcp.stock_history(symbol, end=end, months=2)
        except NseMcpError as error:
            failures += 1
            entry["error"] = str(error)
            results.append(entry)
            continue
        failures = 0
        history = history.filter(pl.col("date").is_between(first, last))
        stored = prices.filter(
            (pl.col("symbol") == symbol)
            & (pl.col("series") == "EQ")
            & pl.col("date").is_between(first, last)
        ).collect()
        result = compare(stored, history)
        entry.update(sources=sorted(stored["source"].unique().to_list()), clean=_clean(result))
        entry.update(result)
        entry["only_stored_dates"] = sorted(set(stored["date"]) - set(history["date"]))
        results.append(entry)
    return results


# --- delisted symbols --------------------------------------------------------------------------


def delisted_check(
    prices: pl.LazyFrame, symbols: tuple[str, ...] = DELISTED
) -> list[dict[str, Any]]:
    """Each symbol's stored span, and how many sessions inside it the symbol is missing from."""
    sessions = pl.Series("date", full_sessions(prices), dtype=pl.Date)
    out = []
    for symbol in symbols:
        days = (
            prices.filter(pl.col("symbol") == symbol)
            .select("date")
            .unique()
            .collect()["date"]
            .sort()
        )
        if days.is_empty():
            out.append({"symbol": symbol, "stored": False})
            continue
        first, last = days[0], days[-1]
        inside = sessions.filter(sessions.is_between(first, last))
        missing = inside.filter(~inside.is_in(days.implode()))
        out.append(
            {
                "symbol": symbol,
                "stored": True,
                "first": first,
                "last": last,
                "rows": days.len(),
                "sessions_in_span": inside.len(),
                "missing_sessions": missing.len(),
                "missing_sample": [str(d) for d in missing.sort().head(5)],
            }
        )
    return out


# --- flags -------------------------------------------------------------------------------------


def _explained(result: dict[str, Any], clean_official_dates: set[date]) -> bool:
    """An NSE MCP difference that is only stored rows NSE MCP lacks (it omits some special
    weekend sessions), every one of them on a day an official file confirms."""
    return (
        not result.get("price_mismatches", 1)
        and not result.get("volume_mismatches", 1)
        and not result.get("only_right", 1)
        and bool(result.get("only_stored_dates"))
        and set(result["only_stored_dates"]) <= clean_official_dates
    )


def verified_flags(
    prices: pl.LazyFrame,
    file_results: list[dict[str, Any]],
    mcp_results: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """One flag per stored (source, year). Official-file source: every stored session of the
    year matches its raw file. Third-party source: at least `MIN_DATES_THIRD_PARTY` official
    files cover the year and every compared row matches. Any NSE MCP difference vetoes."""
    stored = (
        prices.select("source", pl.col("date").dt.year().alias("year"), "date")
        .group_by("source", "year")
        .agg(pl.col("date").n_unique().alias("sessions"))
        .collect()
    )
    clean_official_dates = {r["date"] for r in file_results if r["date"] and r["clean"]}
    flags: dict[str, dict[str, Any]] = {}
    for source, year, sessions in sorted(stored.iter_rows()):
        compared = [
            r
            for r in file_results
            if r["date"] is not None and r["date"].year == year and source in r["sources"]
        ]
        failed = [r for r in compared if not r["clean"]]
        mcp = [r for r in mcp_results if r["year"] == year and source in r.get("sources", [])]
        mcp_bad = [
            r
            for r in mcp
            if r["error"] is None and not r["clean"] and not _explained(r, clean_official_dates)
        ]
        needed = sessions if source == OFFICIAL else MIN_DATES_THIRD_PARTY
        clean_dates = len(compared) - len(failed)
        quarters = {(r["date"].month - 1) // 3 for r in compared if r["clean"]}
        spread = source == OFFICIAL or len(quarters) >= MIN_QUARTERS_THIRD_PARTY
        reason = ""
        if failed:
            reason = f"{len(failed)} official file(s) differ from the stored rows"
        elif mcp_bad:
            reason = f"{len(mcp_bad)} NSE MCP symbol-month(s) differ"
        elif clean_dates < needed:
            reason = f"{clean_dates} of {needed} needed official dates compared"
        elif not spread:
            reason = (
                f"official dates fall in {len(quarters)} quarter(s); "
                f"need {MIN_QUARTERS_THIRD_PARTY}"
            )
        flags[f"{source}:{year}"] = {
            "source": source,
            "year": year,
            "verified": not reason,
            "basis": (
                "store integrity: rows built from these files"
                if source == OFFICIAL
                else "sampled: official dates only, not every session"
            ),
            "reason": reason,
            "stored_sessions": sessions,
            "official_dates_matched": clean_dates,
            "official_dates_differing": len(failed),
            "mcp_symbol_months": len(mcp),
            "mcp_symbol_months_differing": len(mcp_bad),
        }
    return flags


def flags_path(data_dir: Path) -> Path:
    return data_dir / "checks" / VERIFICATION_DIR / "verified.json"


def write_flags(data_dir: Path, flags: dict[str, dict[str, Any]], now: datetime) -> Path:
    target = flags_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    body = {"generated_at": now.astimezone(UTC).isoformat(), "flags": flags}
    temporary.write_text(json.dumps(body, indent=1, default=str), encoding="utf-8")
    os.replace(temporary, target)
    return target


def require_verified(data_dir: Path, source: str, year: int) -> None:
    """Raise `UnverifiedError` unless the source-year has a true flag (backtest loaders call it)."""
    target = flags_path(data_dir)
    if not target.exists():
        raise UnverifiedError("no verification has been run (qp data verify)")
    flags = json.loads(target.read_text(encoding="utf-8"))["flags"]
    flag = flags.get(f"{source}:{year}")
    if flag is None or not flag["verified"]:
        why = flag["reason"] if flag else "not stored"
        raise UnverifiedError(f"{source} {year} is not verified: {why}")


def write_report(
    target: Path,
    *,
    now: datetime,
    flags: dict[str, dict[str, Any]],
    file_results: list[dict[str, Any]],
    mcp_results: list[dict[str, Any]],
    delisted: list[dict[str, Any]],
    planned_missing: list[date],
    mcp_requests: int,
) -> None:
    lines = [
        "# Verification report",
        "",
        f"Generated {now.astimezone(UTC):%Y-%m-%d %H:%M} UTC by `qp data verify`. Tolerance: "
        "Rs 0.01 on open/high/low/close and 1 share on volume, EQ rows only.",
        "",
        "## Source-years",
        "",
        "| Source | Year | Verified | Official dates matched | Differing | NSE MCP months | "
        "MCP differing | Reason |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for flag in flags.values():
        lines.append(
            f"| {flag['source']} | {flag['year']} | {'yes' if flag['verified'] else 'NO'} | "
            f"{flag['official_dates_matched']} | {flag['official_dates_differing']} | "
            f"{flag['mcp_symbol_months']} | {flag['mcp_symbol_months_differing']} | "
            f"{flag['reason']} |"
        )
    compared = [r for r in file_results if r["date"] is not None]
    lines += [
        "",
        "## Official files",
        "",
        f"{len(compared)} files compared, {sum(1 for r in compared if r['clean'])} identical, "
        f"{len(file_results) - len(compared)} unreadable; "
        f"{len(planned_missing)} planned dates have no file yet.",
        "",
        "| Date | File | Matched | Only stored | Only official | Price diffs | Volume diffs |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in sorted(compared, key=lambda r: r["date"]):
        lines.append(
            f"| {r['date']} | {r['file']} | {r['matched']} | {r['only_left']} | "
            f"{r['only_right']} | {r['price_mismatches']} | {r['volume_mismatches']} |"
        )
    for r in file_results:
        if r["error"]:
            lines.append(f"\nUnreadable: {r['file']}: {r['error']}")
    if planned_missing:
        lines += ["", "Planned dates with no file: " + ", ".join(str(d) for d in planned_missing)]
    ok = [r for r in mcp_results if r["error"] is None]
    lines += [
        "",
        "## NSE MCP (get_stock_history, EQ only)",
        "",
        f"{len(mcp_results)} symbol-months sampled, {len(ok)} compared, "
        f"{sum(1 for r in ok if r['clean'])} identical, "
        f"{len(mcp_results) - len(ok)} failed to fetch. Rows matched: "
        f"{sum(r['matched'] for r in ok)}; price differences: "
        f"{sum(r['price_mismatches'] for r in ok)}; volume differences: "
        f"{sum(r['volume_mismatches'] for r in ok)}; stored rows NSE MCP lacks: "
        f"{sum(r['only_left'] for r in ok)}; NSE MCP rows not stored: "
        f"{sum(r['only_right'] for r in ok)}. Requests sent in this run: {mcp_requests} "
        "(answers cached by an earlier run cost none).",
        "",
    ]
    for r in mcp_results:
        if r["error"]:
            lines.append(
                f"- {r['symbol']} {r['year']}-{r['month']:02d}: not compared ({r['error']})"
            )
        elif not r["clean"]:
            lines.append(
                f"- {r['symbol']} {r['year']}-{r['month']:02d}: {r['price_mismatches']} price, "
                f"{r['volume_mismatches']} volume differences, {r['only_left']} only stored, "
                f"{r['only_right']} only NSE; first: {r['samples'][:1]}"
            )
    lines += [
        "",
        "## Delisted symbols",
        "",
        "| Symbol | First | Last stored | Rows | Sessions in span | Missing sessions |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for d in delisted:
        if not d["stored"]:
            lines.append(f"| {d['symbol']} | not stored | | | | |")
        else:
            lines.append(
                f"| {d['symbol']} | {d['first']} | {d['last']} | {d['rows']} | "
                f"{d['sessions_in_span']} | {d['missing_sessions']} |"
            )
    lines.append("")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
