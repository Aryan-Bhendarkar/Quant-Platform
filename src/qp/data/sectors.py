"""Sector labels for the sector cap (owner decision 2026-12-29).

The base label is the `Industry` column of an NSE Indices constituent list, which the owner
downloads by hand and imports. It is today's classification, so:

- a company that changed sector needs a row in `sector_overrides.csv` for the earlier days;
- a company that has left the list has no label. That is more common for companies that later
  disappeared, so check `coverage` by year before these labels enter any backtest.

- the security master holds a few companies as two securities (e.g. CASTROL and CASTROLIND: 13
  liquid-universe names, 527 of 47,200 rows on 2026-12-30), and the older one gets no label.

A ticker is resolved through the security master for the day asked about, so a renamed company
keeps its label and a reused ticker does not borrow another company's.
"""

import csv
import hashlib
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from io import StringIO
from pathlib import Path
from typing import Final, Protocol

import polars as pl

OVERRIDES_FILE: Final = Path(__file__).with_name("sector_overrides.csv")
LIST_COLUMNS: Final = ("Symbol", "ISIN Code", "Industry")
OVERRIDE_COLUMNS: Final = ["symbol", "sector", "from", "to"]
ISIN: Final = re.compile(r"IN[A-Z0-9]{9}[0-9]")
ISSUER: Final = 7  # the ISIN's issuer part, which a split or face-value change keeps
PLACEHOLDER: Final = "DUMMY"  # NSE lists carry placeholder rows during demergers
SMALLEST_SHARE: Final = 0.9  # a new list below this share of the old one is refused


class SectorError(Exception):
    """A sector file is missing, malformed or contradicts itself."""


@dataclass(frozen=True)
class Override:
    symbol: str
    sector: str
    start: date
    end: date | None

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)

    def overlaps(self, other: "Override") -> bool:
        return self.start <= (other.end or date.max) and other.start <= (self.end or date.max)


def read_list(path: Path) -> pl.DataFrame:
    """A constituent list as (symbol, isin, sector). Refuses anything incomplete."""
    rows = list(csv.DictReader(StringIO(path.read_text(encoding="utf-8-sig"))))
    if not rows or any(column not in rows[0] for column in LIST_COLUMNS):
        raise SectorError(f"{path.name}: not a constituent list with columns {LIST_COLUMNS}")
    if any(None in row for row in rows):
        raise SectorError(f"{path.name}: a row has more fields than the header")
    found = [tuple((row[column] or "").strip() for column in LIST_COLUMNS) for row in rows]
    found = [values for values in found if not values[0].startswith(PLACEHOLDER)]
    if not found or any(not all(values) for values in found):
        raise SectorError(f"{path.name}: a row has no symbol, ISIN or industry")
    if bad := [symbol for symbol, isin, _ in found if not ISIN.fullmatch(isin)]:
        raise SectorError(f"{path.name}: not an ISIN for {bad[:5]}")
    frame = pl.DataFrame(found, schema=["symbol", "isin", "sector"], orient="row")
    if frame["symbol"].n_unique() != frame.height:
        raise SectorError(f"{path.name}: a symbol appears twice")
    return frame


def read_overrides(path: Path) -> list[Override]:
    lines = [
        line
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    reader = csv.DictReader(lines)
    if reader.fieldnames != OVERRIDE_COLUMNS:
        raise SectorError(f"{path.name}: the header must be {','.join(OVERRIDE_COLUMNS)}")
    out: list[Override] = []
    for row in reader:
        symbol, sector = (row["symbol"] or "").strip(), (row["sector"] or "").strip()
        try:
            start = date.fromisoformat((row["from"] or "").strip())
            text = (row["to"] or "").strip()
            end = date.fromisoformat(text) if text else None
        except ValueError as error:
            raise SectorError(f"{path.name}: {symbol}: bad date: {error}") from error
        if not symbol or not sector or (end is not None and end < start):
            raise SectorError(f"{path.name}: bad row for {symbol or '(no symbol)'}")
        out.append(Override(symbol, sector, start, end))
    return out


class Sectors:
    """Look up a ticker's sector on a day. `history` is the security master's symbol history."""

    def __init__(
        self, listed: pl.DataFrame, history: pl.DataFrame, overrides: list[Override]
    ) -> None:
        self._spells: dict[str, list[tuple[date, date | None, str]]] = {}
        by_isin: dict[str, str] = {}
        current: dict[str, str] = {}
        issuers: dict[str, set[str]] = {}
        for sid, symbol, isin, start, end in history.select(
            "security_id", "symbol", "isin", "valid_from", "valid_to"
        ).iter_rows():
            self._spells.setdefault(symbol, []).append((start, end, sid))
            if isin:
                by_isin[isin] = sid
                issuers.setdefault(sid, set()).add(isin[:ISSUER])
            if end is None:
                current[symbol] = sid
        self._link(listed, by_isin, current, issuers)
        self._overrides: dict[str, list[Override]] = {}
        known = set(listed["sector"].to_list())
        for override in overrides:
            self._add(override, known)

    def _link(
        self,
        listed: pl.DataFrame,
        by_isin: dict[str, str],
        current: dict[str, str],
        issuers: dict[str, set[str]],
    ) -> None:
        """Attach each listed label to the master's security, by ISIN and then by ticker."""
        self._labels: dict[str, str] = {}
        self._unlinked: dict[str, str] = {}  # listed names the security master does not know
        self._alias: dict[str, str] = {}  # listed tickers newer than the master's spells
        self.unmatched: list[str] = []  # list rows whose ticker the master gives to another ISIN
        for symbol, isin, sector in listed.select("symbol", "isin", "sector").iter_rows():
            sid = by_isin.get(isin)
            held = current.get(symbol)
            # the same ticker under another issuer's ISIN is a different company
            if sid is None and held and isin[:ISSUER] in issuers.get(held, {isin[:ISSUER]}):
                sid = held
            if sid is not None:
                self._labels[sid] = sector
                if symbol not in current:
                    self._alias[symbol] = sid
            elif symbol not in self._spells:
                self._unlinked[symbol] = sector
            else:
                self.unmatched.append(symbol)

    def _add(self, override: Override, known: set[str]) -> None:
        if override.sector not in known:
            raise SectorError(f"override sector not in the list: {override.sector!r}")
        keys = {sid for _, _, sid in self._spells.get(override.symbol, [])}
        if alias := self._alias.get(override.symbol):
            keys.add(alias)
        if not keys and override.symbol not in self._unlinked:
            raise SectorError(f"override for an unknown ticker: {override.symbol}")
        if len(keys) > 1:
            raise SectorError(f"{override.symbol} has been two companies: cannot override")
        key = keys.pop() if keys else override.symbol
        rows = self._overrides.setdefault(key, [])
        if any(override.overlaps(other) for other in rows):
            raise SectorError(f"two overrides overlap for {override.symbol}")
        rows.append(override)

    def _key(self, symbol: str, day: date) -> str | None:
        """The security the ticker meant on `day`; the ticker itself if the master lacks it."""
        spells = self._spells.get(symbol, [])
        ids = {sid for start, end, sid in spells if start <= day and (end is None or day <= end)}
        if ids:
            return ids.pop() if len(ids) == 1 else None
        alias = self._alias.get(symbol)
        if alias is not None and all(end is not None and end < day for _, end, _ in spells):
            return alias  # renamed or relisted after the master was built
        return None if spells else symbol

    def of(self, symbol: str, day: date, *, security_id: str | None = None) -> str | None:
        """`security_id`, when the caller's table already carries it, beats the ticker."""
        key = security_id or self._key(symbol, day)
        if key is None:
            return None
        for override in self._overrides.get(key, []):
            if override.covers(day):
                return override.sector
        return self._labels.get(key) or self._unlinked.get(key)


def table_path(data_dir: Path) -> Path:
    return data_dir / "reference" / "sectors.parquet"


def import_list(data_dir: Path, source: Path, *, now: datetime, allow_smaller: bool = False) -> int:
    """Keep the downloaded file unchanged under raw/ and replace the labels table."""
    frame = read_list(source)
    target = table_path(data_dir)
    if target.exists() and not allow_smaller:
        held = pl.read_parquet(target).height
        if frame.height < SMALLEST_SHARE * held:
            raise SectorError(
                f"{source.name} has {frame.height} names, the table has {held}; "
                "--allow-smaller accepts it"
            )
    body = source.read_bytes()
    raw = data_dir / "raw" / "sectors"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / f"{now:%Y%m%d}-{hashlib.sha256(body).hexdigest()[:12]}.csv").write_bytes(body)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".tmp")
    frame.with_columns(pl.lit(now.date()).alias("list_date")).write_parquet(partial)
    os.replace(partial, target)
    return frame.height


def load(data_dir: Path, history: pl.DataFrame) -> Sectors:
    path = table_path(data_dir)
    if not path.exists():
        raise SectorError("no sector list imported: run `qp data sectors import FILE`")
    return Sectors(pl.read_parquet(path), history, read_overrides(OVERRIDES_FILE))


class Lookup(Protocol):
    def of(self, symbol: str, day: date, *, security_id: str | None = None) -> str | None: ...


def coverage(universe: pl.DataFrame, sectors: Lookup, *, before: date) -> pl.DataFrame:
    """Share of each month's universe that has a label, for months before `before`."""
    kept = universe.filter(pl.col("asof") < before)
    ids = kept["security_id"] if "security_id" in kept.columns else [None] * kept.height
    counts: dict[date, list[int]] = {}
    for asof, symbol, sid in zip(kept["asof"], kept["symbol"], ids, strict=True):
        entry = counts.setdefault(asof, [0, 0])
        entry[0] += 1
        entry[1] += sectors.of(symbol, asof, security_id=sid) is not None
    return pl.DataFrame(
        [(asof, n, k, k / n) for asof, (n, k) in sorted(counts.items())],
        schema={"asof": pl.Date, "names": pl.Int64, "labelled": pl.Int64, "share": pl.Float64},
        orient="row",
    )
