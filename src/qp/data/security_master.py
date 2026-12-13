# ruff: noqa: PLR0911, PLR0912, PLR0915, PLR0917
# (the build is one long linear pass over evidence; splitting it would hide the order of the checks)
"""The security master (P0-11): one permanent `security_id` per company, across renames.

A 2005 ticker and today's ticker of the same company must be one price history, and two
companies that happened to use the same ticker must stay two. The building rule is therefore:
**link only with evidence, and leave the rest unlinked and counted.** A wrong link silently
merges two companies' prices, which is worse than a gap.

Evidence, strongest first:

1. The same ISIN on two tickers that did not trade at the same time.
2. A row in NSE's symbol-change list (or its copy in the marketcalls dataset), accepted only if
   the old ticker's last trade and the new ticker's first trade sit within `EDGE_WINDOW` of the
   effective date. A row the prices contradict is rejected and recorded.
3. The ISIN-to-symbol history shipped with NSEDATA4ME, used for ISINs the price rows lack
   (bhavcopy before 2011 has no ISIN column).

Nothing is guessed: an ended ticker with no explanation stays `ended_unexplained`.

Point in time (CLAUDE.md rules 1 and 2): every row has `as_of`, the first day it is knowable.
`valid_to` is inclusive and is itself future knowledge for any earlier day, so `as_of_view` hides
it, and also hides the delisting, the status and every name that changed after the query day.
Prices are read only before the holdout start.
"""

import hashlib
import itertools
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import yaml

HOLDOUT_FILE = Path(__file__).resolve().parents[3] / "config" / "validation.yaml"
EDGE_WINDOW = timedelta(days=45)  # a rename's old/new ticker may trade this far from its date
EDGE_OVERLAP = timedelta(days=7)  # old ticker may still print a few days after the effective date
SAME_ISIN_OVERLAP = 30  # two tickers sharing an ISIN may overlap by at most this many days
CURRENT_WINDOW = timedelta(days=31)  # a ticker is "still trading" if it printed this near the end
DELIST_SLACK = timedelta(days=7)
MERGER_SLACK = timedelta(days=3)
EVENTS_FILE = Path(__file__).with_name("security_events.csv")
ISIN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")
MONTHS = {
    m: i
    for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}
TWO_DIGIT_YEAR = 100
PIVOT_YEAR = 70

SECURITIES = {
    "security_id": pl.String,
    "isin": pl.String,
    "name": pl.String,
    "first_listed": pl.Date,
    "first_listed_censored": pl.Boolean,  # True: already trading on the first day of our data
    "delisted_on": pl.Date,
    "status": pl.String,
    "status_from": pl.Date,  # first day the status (and delisted_on) is knowable
    "evidence": pl.String,
    "as_of": pl.Date,
}
SYMBOL_HISTORY = {
    "security_id": pl.String,
    "symbol": pl.String,
    "series": pl.String,
    "isin": pl.String,
    "valid_from": pl.Date,
    "valid_to": pl.Date,  # inclusive; null = no end known
    "source": pl.String,
    "as_of": pl.Date,
}
NAME_HISTORY = {
    "security_id": pl.String,
    "name": pl.String,
    "valid_from": pl.Date,
    "valid_to": pl.Date,
    "source": pl.String,
    "as_of": pl.Date,
}
LINKS = {
    "old_symbol": pl.String,
    "new_symbol": pl.String,
    "effective": pl.Date,
    "kind": pl.String,
    "source": pl.String,
    "accepted": pl.Boolean,
    "reason": pl.String,
}
UNRESOLVED = {"kind": pl.String, "key": pl.String, "detail": pl.String}


class SecurityMasterError(Exception):
    """The inputs are unusable (a missing file, a changed layout, a hostile workbook)."""


def holdout_start() -> date:
    """`holdout.start` from the validation settings (read only; research never loads on or after
    this date)."""
    with HOLDOUT_FILE.open(encoding="utf-8") as handle:
        return date.fromisoformat(str(yaml.safe_load(handle)["holdout"]["start"]))


# --- parsing the reference files --------------------------------------------------------------


def parse_nse_date(text: str | None) -> date | None:
    """`06-OCT-2008`, `08-Jan-02` or `2008-10-06`; None for blank. Raises on anything else."""
    if text is None or not text.strip() or text.strip() == "-":
        return None
    value = text.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    match = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{2}|\d{4})", value)
    if not match or match.group(2).upper() not in MONTHS:
        raise SecurityMasterError(f"unreadable date {text!r}")
    year = int(match.group(3))
    if year < TWO_DIGIT_YEAR:  # two-digit years only occur in the ETF list (listings 2001 onward)
        year += 2000 if year < PIVOT_YEAR else 1900
    return date(year, MONTHS[match.group(2).upper()], int(match.group(1)))


def _s(value: str | None) -> str:
    return (value or "").strip()


def _csv(path: Path) -> pl.DataFrame:
    frame = pl.read_csv(path, infer_schema=False, encoding="utf8-lossy")
    return frame.rename({c: c.strip() for c in frame.columns})


def _need(frame: pl.DataFrame, columns: list[str], what: str) -> None:
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise SecurityMasterError(f"{what}: columns {missing} are missing (has {frame.columns})")


def _valid_isin(value: str | None) -> str | None:
    return value.strip() if value and ISIN.fullmatch(value.strip()) else None


def parse_equity_l(path: Path) -> pl.DataFrame:
    """Today's scrip master: symbol, name, series, listing date, ISIN."""
    frame = _csv(path)
    _need(
        frame, ["SYMBOL", "NAME OF COMPANY", "SERIES", "DATE OF LISTING", "ISIN NUMBER"], "EQUITY_L"
    )
    rows = [
        {
            "symbol": _s(r["SYMBOL"]),
            "name": _s(r["NAME OF COMPANY"]),
            "series": _s(r["SERIES"]),
            "listed": parse_nse_date(r["DATE OF LISTING"]),
            "isin": _valid_isin(r["ISIN NUMBER"]),
        }
        for r in frame.iter_rows(named=True)
    ]
    return pl.DataFrame(rows, schema=_LISTING)


def parse_etf_list(path: Path) -> pl.DataFrame:
    frame = _csv(path)
    _need(frame, ["Symbol", "SecurityName", "DateofListing", "ISINNumber"], "eq_etfseclist")
    rows = [
        {
            "symbol": _s(r["Symbol"]),
            "name": _s(r["SecurityName"]),
            "series": "EQ",
            "listed": parse_nse_date(r["DateofListing"]),
            "isin": _valid_isin(r["ISINNumber"]),
        }
        for r in frame.iter_rows(named=True)
    ]
    return pl.DataFrame(rows, schema=_LISTING)


_LISTING = {
    "symbol": pl.String,
    "name": pl.String,
    "series": pl.String,
    "listed": pl.Date,
    "isin": pl.String,
}
_DELISTED = {
    "symbol": pl.String,
    "isin": pl.String,
    "name": pl.String,
    "delisted_on": pl.Date,
    "kind": pl.String,
}
_RENAME = {
    "old_symbol": pl.String,
    "new_symbol": pl.String,
    "effective": pl.Date,
    "name": pl.String,
    "kind": pl.String,
    "source": pl.String,
}
_NAME_CHANGE = {
    "symbol": pl.String,
    "old_name": pl.String,
    "new_name": pl.String,
    "effective": pl.Date,
}
_ISIN_HISTORY = {
    "isin": pl.String,
    "symbol": pl.String,
    "from_date": pl.Date,
    "to_date": pl.Date,
}
_EVENT = {
    "symbol": pl.String,
    "isin": pl.String,
    "event": pl.String,
    "last_trade": pl.Date,
    "delisted_on": pl.Date,
    "into_symbol": pl.String,
    "source": pl.String,
}
MAX_XLSX_BYTES = 32 << 20
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _xml(archive: zipfile.ZipFile, member: str) -> Any:
    from xml.etree import ElementTree  # stdlib only; guarded below  # noqa: PLC0415

    info = archive.getinfo(member)
    if info.file_size > MAX_XLSX_BYTES:
        raise SecurityMasterError(f"{member} is {info.file_size} bytes: refusing to parse it")
    raw = archive.read(member)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:  # no entity tricks in a spreadsheet
        raise SecurityMasterError(f"{member} declares entities: refusing to parse it")
    return ElementTree.fromstring(raw)  # noqa: S314 - DTDs and entities rejected just above


def _excel_date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    text = value.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return date(1899, 12, 30) + timedelta(days=int(float(text)))
    return parse_nse_date(text)


def parse_delisted(path: Path) -> pl.DataFrame:
    """NSE's list of delisted companies (.xlsx, first sheet), read with the standard library so
    no new dependency is needed."""
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as error:
        raise SecurityMasterError(f"{path.name} is not an .xlsx workbook") from error
    with archive:
        strings: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            for item in _xml(archive, "xl/sharedStrings.xml").iter(f"{_MAIN}si"):
                strings.append("".join(t.text or "" for t in item.iter(f"{_MAIN}t")))
        sheet = _xml(archive, "xl/worksheets/sheet1.xml")
    table: list[dict[str, str | None]] = []
    for row in sheet.iter(f"{_MAIN}row"):
        cells: dict[str, str | None] = {}
        for cell in row.findall(f"{_MAIN}c"):
            column = re.sub(r"\d+", "", cell.get("r") or "")
            value = cell.find(f"{_MAIN}v")
            if value is None or value.text is None:
                cells[column] = None
            elif cell.get("t") == "s":
                cells[column] = strings[int(value.text)]
            else:
                cells[column] = value.text
        table.append(cells)
    if not table:
        raise SecurityMasterError("the delisted workbook is empty")
    header = {(v or "").strip().lower(): k for k, v in table[0].items()}
    for need in ("symbol", "isin", "company name", "delisted date", "type of delisting"):
        if need not in header:
            raise SecurityMasterError(
                f"delisted list: column {need!r} missing (has {list(header)})"
            )
    rows = []
    for cells in table[1:]:
        symbol = (cells.get(header["symbol"]) or "").strip()
        when = _excel_date(cells.get(header["delisted date"]))
        if not symbol or when is None:
            continue
        rows.append(
            {
                "symbol": symbol,
                "isin": _valid_isin(cells.get(header["isin"])),
                "name": (cells.get(header["company name"]) or "").strip(),
                "delisted_on": when,
                "kind": (cells.get(header["type of delisting"]) or "").strip(),
            }
        )
    return pl.DataFrame(rows, schema=_DELISTED)


def parse_symbol_changes(path: Path) -> pl.DataFrame:
    frame = _csv(path)
    _need(
        frame, ["NAME OF THE COMPANY", "OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"], "symbolchange"
    )
    rows = [
        {
            "old_symbol": _s(r["OLD SYMBOL"]),
            "new_symbol": _s(r["NEW SYMBOL"]),
            "effective": parse_nse_date(r["EFFECTIVE DATE"]),
            "name": _s(r["NAME OF THE COMPANY"]),
            "kind": "symbol change",
            "source": "nse_symbolchange",
        }
        for r in frame.iter_rows(named=True)
        if _s(r["OLD SYMBOL"]) != _s(r["NEW SYMBOL"])
    ]
    return pl.DataFrame(rows, schema=_RENAME)


def parse_marketcalls_renames(path: Path) -> pl.DataFrame:
    """`symbol_renames.csv` from the marketcalls dataset: NSE's list plus demerger dummy tickers
    that became the listed symbol."""
    frame = _csv(path)
    _need(frame, ["old_symbol", "new_symbol", "effective_date", "type"], "symbol_renames")
    rows = [
        {
            "old_symbol": _s(r["old_symbol"]),
            "new_symbol": _s(r["new_symbol"]),
            "effective": parse_nse_date(r["effective_date"]),
            "name": (r.get("company_or_note") or "").strip(),
            "kind": _s(r["type"]),
            "source": "marketcalls",
        }
        for r in frame.iter_rows(named=True)
        if _s(r["old_symbol"]) != _s(r["new_symbol"])
    ]
    return pl.DataFrame(rows, schema=_RENAME)


def parse_name_changes(path: Path) -> pl.DataFrame:
    frame = _csv(path)
    _need(
        frame,
        ["SYMBOL", "OLD NAME OF THE COMPANY", "NEW NAME OF THE COMPANY", "EFFECTIVE DATE"],
        "namechange",
    )
    rows = [
        {
            "symbol": _s(r["SYMBOL"]),
            "old_name": _s(r["OLD NAME OF THE COMPANY"]),
            "new_name": _s(r["NEW NAME OF THE COMPANY"]),
            "effective": parse_nse_date(r["EFFECTIVE DATE"]),
        }
        for r in frame.iter_rows(named=True)
    ]
    return pl.DataFrame(rows, schema=_NAME_CHANGE)


def read_isin_history(archive_path: Path) -> pl.DataFrame:
    """`data/isin_symbol_map.json` inside the pinned NSEDATA4ME archive, read as data only:
    for each ISIN the tickers it traded under and when."""
    with zipfile.ZipFile(archive_path) as archive:
        names = [n for n in archive.namelist() if n.endswith("data/isin_symbol_map.json")]
        if len(names) != 1:
            raise SecurityMasterError("NSEDATA4ME archive has no data/isin_symbol_map.json")
        if archive.getinfo(names[0]).file_size > MAX_XLSX_BYTES:
            raise SecurityMasterError("isin_symbol_map.json is unexpectedly large")
        table = json.loads(archive.read(names[0]))["isin2hist"]
    rows = [
        {
            "isin": isin,
            "symbol": spell["symbol"],
            "from_date": date.fromisoformat(spell["from_date"]),
            "to_date": date.fromisoformat(spell["to_date"]) if spell.get("to_date") else None,
        }
        for isin, spells in table.items()
        for spell in spells
        if _valid_isin(isin)
    ]
    return pl.DataFrame(rows, schema=_ISIN_HISTORY)


def read_events(path: Path = EVENTS_FILE) -> pl.DataFrame:
    """Hand-recorded corporate events no downloaded file carries (mergers), each with its
    source. Empty cells are allowed only where the column says optional."""
    frame = pl.read_csv(path, infer_schema=False, comment_prefix="#")
    _need(frame, list(_EVENT), "security_events")
    return pl.DataFrame(
        [
            {
                "symbol": _s(r["symbol"]),
                "isin": _valid_isin(r["isin"]),
                "event": _s(r["event"]),
                "last_trade": parse_nse_date(r["last_trade"]),
                "delisted_on": parse_nse_date(r["delisted_on"]),
                "into_symbol": (r["into_symbol"] or "").strip() or None,
                "source": _s(r["source"]),
            }
            for r in frame.iter_rows(named=True)
        ],
        schema=_EVENT,
    )


def summarise_prices(prices: pl.LazyFrame, cutoff: date) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Per (symbol, series) first/last date and day count, and per (symbol, ISIN) first/last
    date, from rows strictly before `cutoff`. The holdout is never read."""
    before = prices.filter(pl.col("date") < cutoff)
    runs = (
        before.group_by("symbol", "series")
        .agg(
            pl.col("date").min().alias("first_date"),
            pl.col("date").max().alias("last_date"),
            pl.len().alias("days"),
        )
        .collect()
    )
    isins = (
        before.filter(pl.col("isin").is_not_null())
        .group_by("symbol", "isin")
        .agg(pl.col("date").min().alias("first_date"), pl.col("date").max().alias("last_date"))
        .collect()
    )
    return runs, isins


GAP_DAYS = 365  # a ticker silent this long may have been reused by another company


def trading_gaps(prices: pl.LazyFrame, cutoff: date) -> pl.DataFrame:
    """Per ticker, the longest silence between two trading days (before `cutoff`) and the day
    trading resumed. Used only to flag possible ticker reuse."""
    return (
        prices.filter(pl.col("date") < cutoff)
        .select("symbol", "date")
        .unique()
        .sort("symbol", "date")
        .with_columns(
            (pl.col("date") - pl.col("date").shift(1).over("symbol")).dt.total_days().alias("gap")
        )
        .group_by("symbol")
        .agg(
            pl.col("gap").max().alias("gap_days"),
            pl.col("date").sort_by("gap").last().alias("resumed"),
        )
        .collect()
    )


# --- the build ---------------------------------------------------------------------------------


@dataclass
class Inputs:
    """Everything the build reads. Every frame follows the schemas above."""

    runs: pl.DataFrame  # symbol, series, first_date, last_date, days
    price_isins: pl.DataFrame  # symbol, isin, first_date, last_date
    listings: pl.DataFrame  # EQUITY_L + ETF list (today's scrip master)
    delisted: pl.DataFrame
    renames: pl.DataFrame
    name_changes: pl.DataFrame
    isin_history: pl.DataFrame
    events: pl.DataFrame
    cutoff: date
    listing_date: date  # date of the scrip master (when the listings were true)
    gaps: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(
            schema={"symbol": pl.String, "gap_days": pl.Int64, "resumed": pl.Date}
        )
    )


@dataclass
class _Node:
    symbol: str
    first: date
    last: date | None  # None: reference-only ticker, no price rows
    series: str
    isins: dict[str, set[str]] = field(default_factory=dict)  # isin -> sources
    current: bool = False  # in today's scrip master
    listed: date | None = None
    name: str | None = None
    open_end: bool = False  # still trading when our price data stops

    def overlaps(self, other: "_Node") -> int:
        """Days the two tickers' trading ranges share (0 if either has no prices)."""
        if self.last is None or other.last is None:
            return 0
        start, end = max(self.first, other.first), min(self.last, other.last)
        return max(0, (end - start).days + 1)


class _Union:
    """Union-find whose root is always the smallest key: the result never depends on order."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, key: str) -> str:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def union(self, a: str, b: str) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a != root_b:
            low, high = sorted((root_a, root_b))
            self.parent[high] = low


@dataclass
class Master:
    securities: pl.DataFrame
    symbol_history: pl.DataFrame
    name_history: pl.DataFrame
    links: pl.DataFrame
    unresolved: pl.DataFrame
    stats: dict[str, int]
    component: dict[str, str]  # symbol -> security_id (the whole chain, any date)
    current_symbols: frozenset[str] = frozenset()  # tickers marked listed today by the build


def security_id_for(symbol: str, first: date) -> str:
    """Stable id from the chain's earliest ticker and its first day: the same inputs always give
    the same id, whatever order they arrive in."""
    return "S" + hashlib.sha1(f"{symbol}|{first.isoformat()}".encode()).hexdigest()[:12]  # noqa: S324


def _day(value: object) -> date:
    if not isinstance(value, date):
        raise SecurityMasterError(f"expected a date, got {value!r}")
    return value


def _make_nodes(inp: Inputs) -> dict[str, _Node]:
    nodes: dict[str, _Node] = {}
    for symbol, runs in inp.runs.group_by("symbol", maintain_order=True):
        rows = runs.sort("days", "series", descending=[True, False])
        nodes[str(symbol[0])] = _Node(
            symbol=str(symbol[0]),
            first=_day(runs["first_date"].min()),
            last=_day(runs["last_date"].max()),
            series=str(rows["series"][0]),
        )
    for row in inp.price_isins.iter_rows(named=True):
        if row["symbol"] in nodes:
            nodes[row["symbol"]].isins.setdefault(row["isin"], set()).add("prices")
    return nodes


def _overlap(
    a: tuple[date, date | None], b_first: date, b_last: date | None, last_open: date
) -> bool:
    end_a = a[1] or last_open
    end_b = b_last or last_open
    return max(a[0], b_first) <= min(end_a, end_b)


def build(inp: Inputs) -> Master:
    stats: defaultdict[str, int] = defaultdict(int)
    unresolved: list[dict[str, str]] = []
    links: list[dict[str, Any]] = []

    def flag(kind: str, key: str, detail: str) -> None:
        stats[f"unresolved_{kind}"] += 1
        unresolved.append({"kind": kind, "key": key, "detail": detail})

    nodes = _make_nodes(inp)
    node: _Node | None
    data_end = inp.cutoff - timedelta(days=1)  # the last day we may read
    stats["price_symbols"] = len(nodes)
    for node in nodes.values():
        assert node.last is not None
        node.open_end = node.last >= data_end - CURRENT_WINDOW

    gapped = {
        str(sym) for sym in inp.gaps.filter(pl.col("gap_days") > GAP_DAYS)["symbol"].to_list()
    }
    for row in inp.gaps.filter(pl.col("gap_days") > GAP_DAYS).iter_rows(named=True):
        if (
            row["symbol"] in nodes
        ):  # not split: no evidence says the later trading is another company
            flag(
                "long_gap_possible_reuse",
                row["symbol"],
                f"silent {row['gap_days']} days, resumed {row['resumed']}",
            )

    # --- today's scrip master: which tickers are listed now, and their ISINs
    for row in inp.listings.iter_rows(named=True):
        node = nodes.get(row["symbol"])
        if node is None:
            nodes[row["symbol"]] = _Node(
                symbol=row["symbol"],
                first=row["listed"] or inp.listing_date,
                last=None,
                series=row["series"],
                isins={row["isin"]: {"scrip_master"}} if row["isin"] else {},
                current=True,
                listed=row["listed"],
                name=row["name"],
            )
            stats["reference_only_symbols"] += 1
            continue
        assert node.last is not None
        if row["listed"] and row["listed"] > node.last + timedelta(days=30) and not node.open_end:
            # listed again long after the old ticker stopped: a reused ticker, or a relisting
            flag(
                "ticker_reused_or_relisted",
                row["symbol"],
                f"old last trade {node.last}, listed {row['listed']}",
            )
            continue
        node.current = True
        node.listed = row["listed"]
        node.name = row["name"]
        if row["isin"]:
            node.isins.setdefault(row["isin"], set()).add("scrip_master")
        if row["listed"] and row["listed"] > node.first + timedelta(days=30):
            stats["listed_after_first_trade"] += 1  # NSE date of listing is later than prices

    # --- third-party ISIN history: ISINs for tickers whose price rows carry none
    for row in inp.isin_history.iter_rows(named=True):
        node = nodes.get(row["symbol"])
        if node is None or node.last is None:
            continue
        if _overlap((row["from_date"], row["to_date"]), node.first, node.last, data_end):
            node.isins.setdefault(row["isin"], set()).add("isin_history")

    # --- the delisted list
    delisting: dict[str, dict[str, Any]] = {}  # symbol -> row, applied to its node
    standalone_delisted: list[dict[str, Any]] = []
    isin_nodes: dict[str, list[str]] = defaultdict(list)
    for node in nodes.values():
        for isin in node.isins:
            isin_nodes[isin].append(node.symbol)
    for row in inp.delisted.iter_rows(named=True):
        node = nodes.get(row["symbol"])
        if node is None and row["isin"] in isin_nodes:
            candidates = sorted(isin_nodes[row["isin"]], key=lambda s: nodes[s].last or date.max)
            node = nodes[candidates[-1]]
        if node is None or node.last is None:
            standalone_delisted.append(row)
            continue
        if node.last > row["delisted_on"] + DELIST_SLACK:
            flag(
                "delisted_but_kept_trading",
                node.symbol,
                f"delisted {row['delisted_on']}, last trade {node.last}",
            )
            continue
        known = set(node.isins)
        if (
            known
            and row["isin"]
            and row["isin"] not in known
            and "prices" in {s for v in node.isins.values() for s in v}
        ):
            flag(
                "delisted_isin_mismatch", node.symbol, f"list {row['isin']}, prices {sorted(known)}"
            )
            continue
        if row["isin"]:
            node.isins.setdefault(row["isin"], set()).add("delisted_list")
        if not node.name and row["name"]:
            node.name = row["name"]
        previous = delisting.get(node.symbol)
        if previous is None or row["delisted_on"] > previous["delisted_on"]:
            delisting[node.symbol] = row
        if node.current:
            node.current = False  # delisted after the scrip master's ticker of the same name

    # --- link tickers
    union = _Union()
    for symbol in nodes:
        union.find(symbol)
    for isin, symbols in sorted(_collect_isins(nodes).items()):
        if len(symbols) < 2:  # noqa: PLR2004
            continue
        ordered = sorted(symbols, key=lambda s: (nodes[s].first, s))
        for a, b in itertools.pairwise(ordered):
            if a in gapped or b in gapped:  # a reused ticker could bridge two companies
                flag("isin_link_skipped_long_gap", f"{a}/{b}", f"ISIN {isin}")
                continue
            if nodes[a].overlaps(nodes[b]) > SAME_ISIN_OVERLAP:
                flag(
                    "same_isin_trading_together",
                    f"{a}/{b}",
                    f"ISIN {isin} on both for {nodes[a].overlaps(nodes[b])} days",
                )
                links.append(_link(a, b, nodes[b].first, "isin", "isin", False, "traded together"))
                continue
            union.union(a, b)
            links.append(_link(a, b, nodes[b].first, "isin", "isin", True, f"same ISIN {isin}"))
    stats["links_isin"] = sum(1 for link in links if link["kind"] == "isin" and link["accepted"])

    accepted_edges: dict[tuple[str, str], date] = {}
    seen_edges: dict[tuple[str, str, date], list[str]] = {}
    for row in inp.renames.sort("effective", "old_symbol", "new_symbol").iter_rows(named=True):
        seen_edges.setdefault((row["old_symbol"], row["new_symbol"], row["effective"]), []).append(
            row["source"]
        )
    for (old, new, when), sources in sorted(
        seen_edges.items(), key=lambda kv: (kv[0][2], kv[0][0], kv[0][1])
    ):
        source = "+".join(sorted(set(sources)))
        accepted, reason = _check_edge(nodes, old, new, when, inp.cutoff)
        links.append(_link(old, new, when, "rename", source, accepted, reason))
        stats["rename_edges_" + ("accepted" if accepted else "rejected")] += 1
        if accepted:
            if (old, new) in accepted_edges:
                continue
            accepted_edges[(old, new)] = when
            if (
                new not in nodes and when >= inp.cutoff
            ):  # a post-cutoff rename: new ticker has no prices
                nodes[new] = _Node(
                    symbol=new,
                    first=when,
                    last=None,
                    series=nodes[old].series,
                    current=nodes[old].current,
                )
                stats["reference_only_symbols"] += 1
            if old in nodes and new in nodes:
                union.union(old, new)
        elif reason not in {"neither ticker in the price data", "old ticker not in the price data"}:
            flag("rename_rejected", f"{old}->{new}", f"{when}: {reason}")

    # --- components -> securities
    groups: defaultdict[str, list[str]] = defaultdict(list)
    for symbol in nodes:
        groups[union.find(symbol)].append(symbol)
    component: dict[str, str] = {}
    sec_rows: list[dict[str, Any]] = []
    hist_rows: list[dict[str, Any]] = []
    for members in groups.values():
        members.sort(key=lambda s: (nodes[s].first, s))
        anchor = nodes[members[0]]
        sid = security_id_for(anchor.symbol, anchor.first)
        for symbol in members:
            component[symbol] = sid
        secs, hist = _security(sid, members, nodes, accepted_edges, delisting, inp, stats, flag)
        sec_rows.append(secs)
        hist_rows.extend(hist)
    for row in standalone_delisted:
        sid = security_id_for(row["symbol"], row["delisted_on"])
        sec_rows.append(
            {
                "security_id": sid,
                "isin": row["isin"],
                "name": row["name"] or None,
                "first_listed": None,
                "first_listed_censored": False,
                "delisted_on": row["delisted_on"],
                "status": "delisted",
                "status_from": row["delisted_on"],
                "evidence": f"delisted_list:{row['kind']};no price rows",
                "as_of": row["delisted_on"],
            }
        )
        stats["delisted_without_prices"] += 1

    securities = pl.DataFrame(sec_rows, schema=SECURITIES).sort("security_id")
    history = pl.DataFrame(hist_rows, schema=SYMBOL_HISTORY).sort(
        "security_id", "valid_from", "symbol"
    )
    names = _names(securities, history, inp, component, flag)
    stats["securities"] = securities.height
    for status, count in securities.group_by("status").len().iter_rows():
        stats[f"status_{status}"] = count
    stats["rename_chains"] = int(
        (
            securities.join(
                history.group_by("security_id").agg(pl.col("symbol").n_unique().alias("n")),
                on="security_id",
            )["n"]
            > 1
        ).sum()
    )
    stats["securities_without_name"] = int(securities["name"].is_null().sum())
    stats["securities_without_isin"] = int(securities["isin"].is_null().sum())
    return Master(
        securities=securities,
        symbol_history=history,
        name_history=names,
        links=pl.DataFrame(links, schema=LINKS),
        unresolved=pl.DataFrame(unresolved, schema=UNRESOLVED),
        stats=dict(stats),
        component=component,
        current_symbols=frozenset(s for s, n in nodes.items() if n.current),
    )


def _link(
    a: str, b: str, when: date, kind: str, source: str, ok: bool, reason: str
) -> dict[str, Any]:
    return {
        "old_symbol": a,
        "new_symbol": b,
        "effective": when,
        "kind": kind,
        "source": source,
        "accepted": ok,
        "reason": reason,
    }


def _collect_isins(nodes: dict[str, _Node]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for node in nodes.values():
        for isin in node.isins:
            out[isin].append(node.symbol)
    return out


def _check_edge(
    nodes: dict[str, _Node], old: str, new: str, when: date, cutoff: date
) -> tuple[bool, str]:
    """Does the price history agree with NSE's symbol-change row?"""
    old_node, new_node = nodes.get(old), nodes.get(new)
    if old_node is None and new_node is None:
        return False, "neither ticker in the price data"
    if old_node is None:
        return False, "old ticker not in the price data"
    if old_node.last is None:
        return False, "old ticker has no price rows"
    if when >= cutoff:
        if new_node is not None and new_node.last is not None:
            return False, "after the cutoff: new ticker already has price rows, cannot be checked"
        # after the holdout start: the prices are not read, so only the old ticker can be checked
        if old_node.last >= cutoff - CURRENT_WINDOW or old_node.current:
            return True, "after the cutoff: old ticker was still trading, new ticker not checked"
        return False, "after the cutoff but the old ticker had already stopped"
    if new_node is None or new_node.last is None:
        return False, "new ticker has no price rows"
    if old_node.last > when + EDGE_OVERLAP:
        return False, f"old ticker kept trading until {old_node.last}"
    if new_node.first < when - EDGE_OVERLAP and new_node.first < old_node.last - timedelta(
        days=EDGE_OVERLAP.days
    ):
        return False, f"new ticker was already trading from {new_node.first}"
    if when - old_node.last > EDGE_WINDOW:
        return False, f"old ticker stopped {(when - old_node.last).days} days before the change"
    if new_node.first - when > EDGE_WINDOW:
        return (
            False,
            f"new ticker first traded {(new_node.first - when).days} days after the change",
        )
    return True, "prices agree"


def _security(
    sid: str,
    members: list[str],
    nodes: dict[str, _Node],
    edges: dict[tuple[str, str], date],
    delisting: dict[str, dict[str, Any]],
    inp: Inputs,
    stats: defaultdict[str, int],
    flag: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    member_set = set(members)
    in_edges = {
        new: when for (old, new), when in edges.items() if old in member_set and new in member_set
    }
    out_edges = {
        old: when for (old, new), when in edges.items() if old in member_set and new in member_set
    }
    priced = [nodes[s] for s in members if nodes[s].last is not None]
    terminal = max(
        (nodes[s] for s in members),
        key=lambda n: (n.last is None, n.last or n.first, n.first, n.symbol),
    )
    evidence: list[str] = []
    hist: list[dict[str, Any]] = []
    for symbol in members:
        node = nodes[symbol]
        start = node.first
        if symbol in in_edges:
            start = min(start, in_edges[symbol]) if node.last else in_edges[symbol]
        elif node.last is None and priced:
            # linked by ISIN to earlier tickers: it cannot have existed before they stopped
            start = max(start, max(p.last for p in priced if p.last) + timedelta(days=1))
        end: date | None
        if symbol in out_edges:
            successor_start = out_edges[symbol]
            end = successor_start - timedelta(days=1)
            if node.last and node.last > end:
                end = node.last
        elif node.last is None or node.open_end or node.current:
            end = None
        else:
            end = node.last
        top = max(("prices",) if node.last else ("scrip_master",), key=len)
        hist.append(
            {
                "security_id": sid,
                "symbol": symbol,
                "series": node.series,
                "isin": _latest_isin(node),
                "valid_from": start,
                "valid_to": end,
                "source": top
                + ("+symbolchange" if symbol in in_edges or symbol in out_edges else ""),
                "as_of": start,
            }
        )
    first_trade = min((n.first for n in priced), default=min(nodes[s].first for s in members))
    censored = bool(priced) and first_trade <= _day(inp.runs["first_date"].min())
    listed_dates = [n.listed for n in (nodes[s] for s in members) if n.listed]
    first_listed = (
        min([first_trade, *listed_dates]) if priced else min(listed_dates, default=first_trade)
    )

    # status
    status, status_from, delisted_on = "active", first_listed, None
    final_end = next((h["valid_to"] for h in hist if h["symbol"] == terminal.symbol), None)
    event = _event_for(terminal, inp.events)
    if terminal.current:
        status = "active"
        evidence.append("scrip_master")
    elif terminal.symbol in delisting:
        row = delisting[terminal.symbol]  # only the chain's last ticker can end the company
        status, delisted_on = "delisted", row["delisted_on"]
        status_from = row["delisted_on"]
        evidence.append(f"delisted_list:{row['kind']}")
    elif event is not None:
        status = "merged" if event["event"] == "merged" else event["event"]
        delisted_on = event["delisted_on"]
        status_from = event["delisted_on"] or (
            terminal.last + timedelta(days=1) if terminal.last else first_listed
        )
        evidence.append(f"events:{event['source']}")
    elif terminal.last is None or terminal.open_end:
        status = "ended_after_cutoff"  # last print is at the edge of what we may read
        status_from = inp.cutoff
        stats["ended_after_cutoff"] += 1
    else:
        status = "ended_unexplained"
        assert terminal.last is not None
        status_from = terminal.last + timedelta(days=1)
        stats["ended_unexplained"] += 1
    if len(members) > 1:
        evidence.append(f"renames:{len(members) - 1}")
    isin = _latest_isin(terminal) or next(
        (i for n in reversed(priced) if (i := _latest_isin(n))), None
    )
    name = terminal.name or next((nodes[s].name for s in members if nodes[s].name), None)
    if final_end is not None and status == "active":
        final_end = None
    return (
        {
            "security_id": sid,
            "isin": isin,
            "name": name,
            "first_listed": first_listed,
            "first_listed_censored": censored,
            "delisted_on": delisted_on,
            "status": status,
            "status_from": status_from,
            "evidence": ";".join(evidence) or "prices_only",
            "as_of": first_listed,
        },
        hist,
    )


def _latest_isin(node: _Node) -> str | None:
    """The ISIN to show for a ticker: one seen in prices if any, else any, deterministically."""
    if not node.isins:
        return None
    ranked = sorted(node.isins, key=lambda i: ("prices" not in node.isins[i], i))
    return ranked[-1] if "prices" in node.isins[ranked[-1]] else ranked[0]


def _event_for(node: _Node, events: pl.DataFrame) -> dict[str, Any] | None:
    for row in events.iter_rows(named=True):
        if row["symbol"] != node.symbol or node.last is None or row["last_trade"] is None:
            continue
        if abs(node.last - row["last_trade"]) > MERGER_SLACK:
            continue
        if row["isin"] and node.isins and row["isin"] not in node.isins:
            continue
        return row
    return None


def _names(
    securities: pl.DataFrame,
    history: pl.DataFrame,
    inp: Inputs,
    component: dict[str, str],
    flag: Any,
) -> pl.DataFrame:
    """Name spells per security: what the company was called on each day, from NSE's name-change
    list. A company with no recorded change keeps the one name we have."""
    changes: defaultdict[str, list[tuple[date, str, str]]] = defaultdict(list)
    for row in inp.name_changes.iter_rows(named=True):
        sid = component.get(row["symbol"])
        if sid is not None and row["effective"] is not None:
            changes[sid].append((row["effective"], row["old_name"], row["new_name"]))
    out: list[dict[str, Any]] = []
    for sec in securities.iter_rows(named=True):
        sid = sec["security_id"]
        start = sec["first_listed"] or sec["as_of"]
        events = sorted(set(changes.get(sid, [])))
        # keep the last of several changes on one day
        by_day: dict[date, tuple[str, str]] = {}
        for day, old, new in events:
            by_day[day] = (old, new)
        days = sorted(by_day)
        if not days:
            if sec["name"]:
                out.append(
                    _name_row(sid, sec["name"], start, None, "scrip_master_or_delisted_list", start)
                )
            continue
        for day, nxt in itertools.pairwise(days):
            if _plain_name(by_day[day][1]) != _plain_name(by_day[nxt][0]):
                flag("name_chain_gap", sid, f"{by_day[day][1]!r} then {by_day[nxt][0]!r} on {nxt}")
        first = days[0]
        if first > start:
            out.append(
                _name_row(
                    sid, by_day[first][0], start, first - timedelta(days=1), "namechange", start
                )
            )
        for i, day in enumerate(days):
            end = days[i + 1] - timedelta(days=1) if i + 1 < len(days) else None
            out.append(
                _name_row(sid, by_day[day][1], max(day, start), end, "namechange", max(day, start))
            )
    return pl.DataFrame(out, schema=NAME_HISTORY).sort("security_id", "valid_from")


def _plain_name(name: str) -> str:
    """Names compared without case, spacing or dash style (NSE files vary in all three)."""
    return re.sub(r"[\s\u2013\u2014-]+", " ", name).strip().casefold()


def _name_row(
    sid: str, name: str, start: date, end: date | None, source: str, as_of: date
) -> dict[str, Any]:
    return {
        "security_id": sid,
        "name": name,
        "valid_from": start,
        "valid_to": end,
        "source": source,
        "as_of": as_of,
    }


# --- point-in-time reads -----------------------------------------------------------------------


def _hide_future_end(frame: pl.DataFrame, day: date) -> pl.DataFrame:
    """`valid_to` on or after `day` describes an end nobody could know yet: show it as open."""
    return frame.with_columns(
        pl.when(pl.col("valid_to") >= day)
        .then(None)
        .otherwise(pl.col("valid_to"))
        .alias("valid_to")
    )


def history_as_of(history: pl.DataFrame, day: date) -> pl.DataFrame:
    """Symbol spells as known at the close of `day`: only spells that had started, ends not yet
    reached hidden."""
    return _hide_future_end(history.filter(pl.col("as_of") <= day), day)


def names_as_of(names: pl.DataFrame, day: date) -> pl.DataFrame:
    return _hide_future_end(names.filter(pl.col("as_of") <= day), day)


def securities_as_of(master: Master, day: date) -> pl.DataFrame:
    """The securities known on `day`, with the name, status and delisting date as they were then.
    A company delisted after `day` is simply active; its later name is not shown."""
    known = master.securities.filter(pl.col("as_of") <= day)
    current_names = (
        names_as_of(master.name_history, day)
        .filter(pl.col("valid_from") <= day)
        .filter(pl.col("valid_to").is_null() | (pl.col("valid_to") >= day))
        .sort("valid_from")
        .group_by("security_id")
        .agg(pl.col("name").last().alias("name_then"))
    )
    visible = pl.col("status_from") <= day
    return (
        known.join(current_names, on="security_id", how="left")
        .with_columns(
            pl.when(visible).then(pl.col("status")).otherwise(pl.lit("active")).alias("status"),
            pl.when(visible).then(pl.col("delisted_on")).otherwise(None).alias("delisted_on"),
            pl.when(visible).then(pl.col("status_from")).otherwise(None).alias("status_from"),
            pl.col("name_then").alias("name"),
        )
        .drop("name_then")
    )


def resolve(history: pl.DataFrame, symbol: str, day: date) -> str | None:
    """The security a ticker meant on `day`; None if it meant nothing yet (or any more)."""
    hit = history_as_of(history, day).filter(
        (pl.col("symbol") == symbol)
        & (pl.col("valid_from") <= day)
        & (pl.col("valid_to").is_null() | (pl.col("valid_to") >= day))
    )
    ids = hit["security_id"].unique().to_list()
    if len(ids) > 1:
        raise SecurityMasterError(f"{symbol} on {day} maps to {len(ids)} securities: {sorted(ids)}")
    return str(ids[0]) if ids else None


def symbols_of(history: pl.DataFrame, security_id: str, day: date) -> list[str]:
    """The tickers a security traded under on `day`."""
    hit = history_as_of(history, day).filter(
        (pl.col("security_id") == security_id)
        & (pl.col("valid_from") <= day)
        & (pl.col("valid_to").is_null() | (pl.col("valid_to") >= day))
    )
    return sorted(hit["symbol"].unique().to_list())


# --- the report on the first day of data ---------------------------------------------------------


def classify_first_day(master: Master, day_prices: pl.DataFrame, current: set[str]) -> pl.DataFrame:
    """Classify each ticker trading on `day_prices`' date that is missing from today's scrip
    master as renamed / merged / delisted / unknown, with its share of that day's traded value.
    This is a report on history, never a feature: it uses today's knowledge on purpose."""
    total = float(day_prices["turnover"].sum())
    status = {r["security_id"]: r["status"] for r in master.securities.iter_rows(named=True)}
    by_symbol = day_prices.group_by("symbol").agg(pl.col("turnover").sum().alias("value"))
    rows = []
    for symbol, value in by_symbol.iter_rows():
        if symbol in current:
            continue
        sid = master.component.get(symbol)
        state = status.get(sid or "", "unlinked")
        sec = master.securities.filter(pl.col("security_id") == sid)
        chain_active = state == "active"
        if chain_active:
            klass = "renamed"
        elif state == "merged":
            klass = "merged"
        elif state == "delisted":
            klass = "delisted"
        else:
            klass = "unknown"
        rows.append(
            {
                "symbol": symbol,
                "security_id": sid,
                "class": klass,
                "status": state,
                "value": float(value or 0),
                "share": float(value or 0) / total if total else 0.0,
                "evidence": sec["evidence"][0] if sec.height else "",
            }
        )
    return pl.DataFrame(rows).sort("value", descending=True)


def stamp(master: Master, listing_date: date) -> dict[str, Any]:
    return {
        "built_at": datetime.now().astimezone().isoformat(),
        "scrip_master": listing_date.isoformat(),
        **master.stats,
    }


# --- reading the real files and writing the tables ----------------------------------------------


def _latest(folder: Path, pattern: str) -> tuple[Path, date]:
    """The newest dated copy of a reference file: `<folder>/<YYYY-MM-DD>/<pattern>`."""
    found = sorted(
        p for p in folder.glob(f"*/{pattern}") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.parent.name)
    )
    if not found:
        raise SecurityMasterError(f"no {pattern} under {folder}")
    return found[-1], date.fromisoformat(found[-1].parent.name)


def load_inputs(data_dir: Path, cutoff: date | None = None) -> Inputs:
    """Read the filed reference files, the third-party tables and the price store (before the
    holdout) into one `Inputs`."""
    from qp.data.store import scan_prices  # noqa: PLC0415

    cutoff = min(cutoff or holdout_start(), holdout_start())  # never past the holdout
    reference = data_dir / "raw" / "reference"
    equity_l, listing_date = _latest(reference / "EQUITY_L", "EQUITY_L.csv")
    etf, _ = _latest(reference / "eq_etfseclist", "eq_etfseclist.csv")
    delisted, _ = _latest(reference / "delisted", "*.xlsx")
    symbolchange, _ = _latest(reference / "symbolchange", "symbolchange.csv")
    namechange, _ = _latest(reference / "namechange", "namechange.csv")
    third = data_dir / "raw" / "third_party"
    marketcalls = sorted(third.glob("marketcalls/*/symbol_renames.csv"))
    archives = sorted(third.glob("nsedata4me/*/NSEDATA4ME-*.zip"))
    if not marketcalls or not archives:
        raise SecurityMasterError(f"the marketcalls or NSEDATA4ME copy is missing under {third}")
    runs, isins = summarise_prices(scan_prices(data_dir), cutoff)
    gaps = trading_gaps(scan_prices(data_dir), cutoff)
    listings = pl.concat([parse_equity_l(equity_l), parse_etf_list(etf)]).unique(
        subset=["symbol"], keep="first", maintain_order=True
    )
    renames = pl.concat(
        [parse_symbol_changes(symbolchange), parse_marketcalls_renames(marketcalls[-1])]
    )
    return Inputs(
        runs=runs,
        price_isins=isins,
        listings=listings,
        delisted=parse_delisted(delisted),
        renames=renames,
        name_changes=parse_name_changes(namechange),
        isin_history=read_isin_history(archives[-1]),
        events=read_events(),
        cutoff=cutoff,
        listing_date=listing_date,
        gaps=gaps,
    )


def write_master(master: Master, data_dir: Path, listing_date: date) -> Path:
    """Replace the master tables under `reference/security_master/` (each file atomically)."""
    import os  # noqa: PLC0415

    folder = data_dir / "reference" / "security_master"
    folder.mkdir(parents=True, exist_ok=True)
    for name, frame in (
        ("securities", master.securities),
        ("symbol_history", master.symbol_history),
        ("name_history", master.name_history),
        ("links", master.links),
        ("unresolved", master.unresolved),
    ):
        temporary = folder / f"{name}.parquet.tmp"
        frame.write_parquet(temporary)
        os.replace(temporary, folder / f"{name}.parquet")
    (folder / "build.json").write_text(
        json.dumps(stamp(master, listing_date), indent=1), encoding="utf-8"
    )
    return folder


def first_day_report(master: Master, inp: Inputs, data_dir: Path) -> pl.DataFrame:
    """Classify the tickers that traded on the first day of data and are missing from today's
    scrip master (the ticket's report). Reads that one day only."""
    from qp.data.store import scan_prices  # noqa: PLC0415

    first_day = inp.runs["first_date"].min()
    day = scan_prices(data_dir).filter(pl.col("date") == first_day).collect()
    return classify_first_day(master, day, set(master.current_symbols))
