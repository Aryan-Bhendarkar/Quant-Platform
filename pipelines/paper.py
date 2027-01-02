"""What the paper OMS needs from the data layer (`qp.execution` may not import `qp.data`).

`LiveInputs` is the practice account's `pipelines.practice.Inputs` on live days (P1-13). Anything
not loaded or stale is passed as unknown. Two things have no "unknown" in the context, so they raise
`InputsUnavailable` and nothing is ordered: ex-dates not covered, and (for a session) an unreadable
split or no prices.

Not called by the daily run: wiring orders into `qp run daily` is not built yet.
"""

from __future__ import annotations

import csv
import math
import os
import re
import sys
from collections.abc import Callable, Collection, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Final

import polars as pl

from qp.data import (
    corporate_actions,
    price_bands,
    quality,
    risk_flags,
    sectors,
    security_master,
)
from qp.data.calendar import IST, CalendarError, NseCalendar
from qp.data.nse_mcp import HELD_SERIES, close_verification
from qp.data.smartapi import read_broker_prices
from qp.data.store import scan_prices
from qp.decision.portfolio import PortfolioConfig, ewma_covariance
from qp.decision.stops import average_true_range
from qp.execution.types import CloseCheck, DayBar, MarketContext, SessionData
from qp.features.compute import known_after
from qp.risk import gate
from qp.risk.config import RiskConfig
from qp.risk.marks import UNCHECKED_LIMIT
from qp.validation.backtest import with_stuck
from qp.validation.guard import OPERATIONAL, opened, require_operational
from qp.validation.holdout import HoldoutError

# An ex-date list this many sessions old may miss an announcement made since. Unverified: it
# rests on companies having to give at least three working days' notice of a record date.
EX_DATES_MAX_AGE: Final = 3
_LOOKBACK: Final = timedelta(days=460)  # over the covariance window of 252 sessions
_RANGE: Final = re.compile(r"(\d{2}-\d{2}-\d{4})-to-(\d{2}-\d{2}-\d{4})")
_PRICES: Final = ("open", "high", "low", "close")
_COLUMNS: Final = ("date", "symbol", "series", "isin", *_PRICES, "volume")
# an owner's row of this purpose in `corporate_actions_recorded.csv`: no split or bonus that day,
# whatever NSE's file or the price move says
NO_ACTION: Final = "NO ACTION"
_OWNER: Final = "owner"  # a recorded row's source here: applied unconfirmed, `_disbelief` judges
# a factor further from 1 than a day's price band must be nearer the price move than no change is
_TELLING: Final = 0.2
_PRACTICE: Final = os.path.normcase(os.path.realpath(Path(__file__).with_name("practice.py")))
_READ_ERRORS: Final = (OSError, ValueError, KeyError, csv.Error, pl.exceptions.PolarsError)


class InputsUnavailable(Exception):  # noqa: N818 - "unknown", and there is no safe default
    """The evening's data cannot be trusted enough to settle or to order."""


def close_check(data_dir: Path, session: date, symbols: Collection[str]) -> CloseCheck:
    """Ask `close_verification` about every symbol whose close of `session` is to be used. Live
    gating only: it has no as-of, so never use it to replay past decisions (ADR 0024). Only an
    operational caller may ask: this file may read the holdout, so it must not do so for others."""
    require_operational("close_check")
    found = close_verification(data_dir, session, symbols)
    return CloseCheck(session, frozenset(symbols), dict(found.unverified))


def unchecked_sessions(
    data_dir: Path, sessions: Sequence[date], held: Collection[str]
) -> int | None:
    """How many of the latest `sessions` (oldest first, ending at the last one) in a row have a
    `held` close that is still unchecked. Judged as known now, so a file or a check that arrives
    late ends the count. A name with no close on a session whose official file is held did not
    trade: that is fix 11's case, not this one. Without the file nothing says so, and the session
    counts. None, which stops trading, for fewer than `UNCHECKED_LIMIT` sessions or ones not in
    order."""
    require_operational("close_check")
    if len(sessions) < UNCHECKED_LIMIT or any(a >= b for a, b in pairwise(sessions)):
        return None
    count = 0
    for session in reversed(sessions):
        if not held:
            break
        found = close_verification(data_dir, session, held)
        if not found.unverified or (found.official_day and not found.traded_unverified):
            break
        count += 1
    return count


def _require_caller(what: str) -> None:
    """For a `LiveInputs` method: whoever called it must be operational. `pipelines/practice.py`
    only drives the instance it is handed, so the file that called into it is the one judged."""
    if opened():
        return
    frame = sys._getframe(2)
    name = os.path.normcase(os.path.realpath(frame.f_code.co_filename))
    while name == _PRACTICE and frame.f_back is not None:
        frame = frame.f_back
        name = os.path.normcase(os.path.realpath(frame.f_code.co_filename))
    if name not in OPERATIONAL:
        raise HoldoutError(f"{what} would load the locked holdout, and {name} may not")


def _disbelief(
    symbol: str,
    closes: tuple[float, float],
    ratio: Decimal,
    ex_dates: list[date],
    said_none: bool,
) -> str:
    """The one judgement of a ratio about to be booked against the move between the last two
    closes: why it is not believable, or "". A ratio of 1 means no action on file, and there an
    owner's `NO_ACTION` row settles it; any other ratio is always judged."""
    before, after = closes
    if ratio == 1 and (said_none or not _usable(before)):
        return ""
    if not _usable(before):
        return f"{symbol}: no usable close to check the ratio {ratio} against"
    factor, move = 1 / float(ratio), after / before
    nearer_none = abs(math.log(move / factor)) > abs(math.log(move))
    if abs(move / factor - 1) <= quality.EXPLAIN_TOLERANCE and not (
        abs(factor - 1) > _TELLING and nearer_none
    ):
        return ""
    why = "with no action on file" if ratio == 1 else f"which contradicts the ratio {ratio} on file"
    days = ", ".join(str(d) for d in ex_dates)
    return (
        f"{symbol}: the price moved {move:.3f}x, {why}. In {corporate_actions.RECORDED_FILE.name} "
        f"record the right split or bonus, or if there is none add a row for {symbol} on {days} "
        f"with purpose {NO_ACTION}"
    )


# -- corporate actions ------------------------------------------------------------------------


def _back(calendar: NseCalendar, day: date, sessions: int) -> date:
    for _ in range(sessions):
        day = calendar.previous_session(day)
    return day


def _downloaded(data_dir: Path) -> dict[str, date]:
    """File name to the IST day it was downloaded, from the inbox's manifest."""
    manifest = data_dir / "raw" / "manifest_manual.csv"
    folder = "/".join(corporate_actions.RAW_FOLDER) + "/"
    got: dict[str, date] = {}
    if manifest.exists():
        with manifest.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                # a row whose file has since gone proves nothing
                if row["path"].startswith(folder) and (data_dir / row["path"]).is_file():
                    when = datetime.fromisoformat(row["retrieved_at"]).astimezone(IST).date()
                    got[row["path"].removeprefix(folder)] = when
    return got


def _covers(name: str, day: date) -> bool:
    """Whether the ex-date range in the file's name holds `day`."""
    found = _RANGE.search(name)
    if found is None:
        return False
    first, last = (datetime.strptime(x, "%d-%m-%Y").date() for x in found.groups())  # noqa: DTZ007
    return first <= day <= last


def _newest_listing(raw: pl.DataFrame, got: dict[str, date]) -> pl.DataFrame:
    """Where files disagree the newest covering one wins: a row goes if a file downloaded later
    covers its ex-date, whether or not that file still lists it. A file with no download record
    (the hand-filed history) gives way only where a dated one lists that symbol and ex-date."""
    ranges = []
    for name, when in got.items():
        if found := _RANGE.search(name):
            first, last = (datetime.strptime(x, "%d-%m-%Y").date() for x in found.groups())  # noqa: DTZ007
            ranges.append((first, last, when))
    newest = {
        day: max((when for first, last, when in ranges if first <= day <= last), default=date.min)
        for day in raw["ex_date"].unique().to_list()
    }
    listed: set[tuple[str, date]] = set()
    keep = []
    for name, symbol, day in raw.select("source", "symbol", "ex_date").iter_rows():
        had = got.get(name)
        keep.append(had is None or had >= newest[day])
        if had is not None and keep[-1]:
            listed.add((symbol, day))
    for i, (name, symbol, day) in enumerate(raw.select("source", "symbol", "ex_date").iter_rows()):
        if name not in got and (symbol, day) in listed:
            keep[i] = False
    return raw.filter(pl.Series(keep, dtype=pl.Boolean))


def _actions_covering(
    data_dir: Path,
    day: date,
    calendar: NseCalendar,
    *,
    before: date | None = None,
    newest: bool = True,
) -> pl.DataFrame:
    """The rows of the filed and hand-recorded actions, less any file downloaded on or after
    `before`. Raises unless a file covering ex-date `day` was downloaded recently enough. A file
    with no download record proves no coverage, but what it lists still counts. With `newest`,
    only what the newest covering file says (`_newest_listing`)."""
    require_operational("_actions_covering")
    try:
        got = _downloaded(data_dir)
        late = [name for name, when in got.items() if before is not None and when >= before]
        oldest = _back(calendar, day, EX_DATES_MAX_AGE)
        if not any(
            _covers(name, day) and when >= oldest and name not in late for name, when in got.items()
        ):
            raise InputsUnavailable(
                f"ex-date {day} is not covered: download the NSE corporate-action file for it "
                f"(one saved on or after {oldest}) and run `qp data inbox`"
            )
        raw = corporate_actions.read_nse_files(data_dir).filter(~pl.col("source").is_in(late))
        if newest:
            raw = _newest_listing(raw, {n: w for n, w in got.items() if n not in late})
        return pl.concat([raw, corporate_actions.read_recorded()])
    except (corporate_actions.ActionsError, CalendarError, *_READ_ERRORS) as error:
        raise InputsUnavailable(f"ex-date files cannot be read: {error}") from error


def ex_dates(data_dir: Path, trade_date: date, calendar: NseCalendar) -> frozenset[str]:
    """The stocks whose ex-date is `trade_date`, as announced in files held before it. It does not
    stop at the holdout, so only an operational caller may ask. Every purpose and every file
    counts. NSE files a row under the company's latest symbol, so every symbol the security master
    has for that company is returned; without a master, only the symbol filed."""
    require_operational("ex_dates")
    rows = _actions_covering(data_dir, trade_date, calendar, before=trade_date, newest=False)
    due = rows.filter((pl.col("ex_date") == trade_date) & pl.col("series").is_in(HELD_SERIES))
    found = set(due["symbol"].to_list())
    path = data_dir / "reference" / "security_master" / "symbol_history.parquet"
    try:
        history = pl.read_parquet(path, columns=["security_id", "symbol"])
    except _READ_ERRORS:
        return frozenset(found)
    ids = history.filter(pl.col("symbol").is_in(sorted(found)))["security_id"]
    return frozenset(
        found | set(history.filter(pl.col("security_id").is_in(ids.implode()))["symbol"])
    )


# -- the practice account's data --------------------------------------------------------------


def _rows(data_dir: Path, symbols: Collection[str], first: date, last: date) -> pl.DataFrame:
    """Stored daily rows as traded: the bhavcopy's (EQ, else BE or BZ), else the broker's."""
    require_operational("_rows")
    wanted = (
        pl.col("symbol").is_in(sorted(symbols))
        & pl.col("date").is_between(first, last)
        & pl.col("series").is_in(HELD_SERIES)
    )
    official = (
        scan_prices(data_dir)
        .filter(wanted)
        .select(_COLUMNS)
        .collect()
        .sort(pl.col("series") != "EQ", maintain_order=True)
        .unique(["date", "symbol"], keep="first", maintain_order=True)
    )
    broker = (
        read_broker_prices(data_dir)
        .filter(wanted)
        .with_columns(pl.lit(None, pl.String).alias("isin"))
        .select(_COLUMNS)
        .join(official.select("date", "symbol"), on=["date", "symbol"], how="anti")
    )
    return pl.concat([official, broker]).sort("date", "symbol")


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 4)))


def _usable(value: object) -> bool:
    return isinstance(value, float) and math.isfinite(value) and value > 0


class LiveInputs:
    """`pipelines.practice.Inputs` over the stored data. Only an operational file may build one:
    it reads past the holdout.

    `wanted` are the names that may be bought (the dummy basket). `pending_sessions` is the
    caller's count of sessions not yet processed; None is unknown and halts.
    """

    def __init__(  # noqa: PLR0917 (the inputs of one evening)
        self,
        data_dir: Path,
        calendar: NseCalendar,
        config: RiskConfig,
        wanted: frozenset[str],
        running_share: Decimal,
        pending_sessions: int | None,
        alert: Callable[[str], None],
    ) -> None:
        require_operational("LiveInputs")
        self.data_dir, self.calendar, self.config = data_dir, calendar, config
        self.wanted, self.running_share = wanted, running_share
        self.pending_sessions, self.alert = pending_sessions, alert
        self.safe = config.kill_switch.safe_etf
        self.etfs = frozenset(config.instruments.allowed_etfs)
        self._asked: dict[date, frozenset[str]] = {}

    def _names(self, symbols: frozenset[str]) -> frozenset[str]:
        return self.wanted | symbols | {self.safe}

    # -- loading --------------------------------------------------------------------------------

    def _history(self) -> pl.DataFrame | None:
        """The security master's symbol spells, or None (renames are then not linked)."""
        _require_caller("_history")
        path = self.data_dir / "reference" / "security_master" / "symbol_history.parquet"
        try:
            return pl.read_parquet(path)
        except _READ_ERRORS as error:
            self.alert(f"no security master, sectors and renames unknown: {error}")
            return None

    def _adjusted(
        self, names: Collection[str], day: date, actions: pl.DataFrame
    ) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, list[date]]]:
        """(prices of `names` up to `day`, adjusted as of `day` and filed under today's symbol;
        the split and bonus rows, applied or not, likewise; each name's `NO_ACTION` days)."""
        _require_caller("_adjusted")
        history = self._history()
        aliases: dict[str, set[str]] = {name: {name} for name in names}
        if history is not None:
            known = security_master.history_as_of(history, day)
            for name, found in aliases.items():
                ids = known.filter(pl.col("symbol") == name)["security_id"]
                found.update(known.filter(pl.col("security_id").is_in(ids.implode()))["symbol"])
        every = set().union(*aliases.values())
        rows = _rows(self.data_dir, every, day - _LOOKBACK, day)
        try:
            mine = actions.filter(pl.col("symbol").is_in(sorted(every)))
            mine, said_none = self._overridden(mine, aliases, history, day)
            table = corporate_actions.build_actions(mine, history, rows).frame
            adjusted = corporate_actions.adjusted_prices(rows, table, day, history, keep_key=True)
        except (corporate_actions.ActionsError, *_READ_ERRORS) as error:
            raise InputsUnavailable(f"prices cannot be adjusted: {error}") from error
        factors = table.filter(pl.col("kind").is_in(corporate_actions.FACTOR_KINDS))
        prices, filed = [adjusted.clear()], [factors.clear()]
        for name in sorted(names):
            own = adjusted.filter(pl.col("symbol").is_in(sorted(aliases[name])))
            if own.is_empty():
                continue
            key = own.sort("date", pl.col("symbol") == name)["security_key"][-1]
            prices.append(
                own.filter(pl.col("security_key") == key)
                .sort("date", pl.col("symbol") != name)
                .unique("date", keep="first", maintain_order=True)
                .with_columns(pl.lit(name).alias("symbol"))
            )
            filed.append(
                factors.filter(pl.col("symbol").is_in(sorted(aliases[name]))).with_columns(
                    pl.lit(name).alias("symbol")
                )
            )
        none_days = {
            name: [day for symbol, day in said_none if symbol in aliases[name]] for name in names
        }
        return pl.concat(prices), pl.concat(filed), none_days

    def _overridden(
        self,
        actions: pl.DataFrame,
        aliases: dict[str, set[str]],
        history: pl.DataFrame | None,
        day: date,
    ) -> tuple[pl.DataFrame, set[tuple[str, date]]]:
        """The way past a wrong or unreadable NSE row: a hand-recorded split or bonus replaces
        NSE's rows of that symbol within `RECORDED_WINDOW_DAYS` (one event, however NSE dates
        it), and a `NO_ACTION` row removes those of its own day. Also returns the `NO_ACTION`
        (symbol, day) pairs."""
        _require_caller("_overridden")
        ours = pl.col("source") == corporate_actions.RECORDED_FILE.name
        recorded = actions.filter(ours).with_columns(pl.lit(_OWNER).alias("source"))
        splits = (
            corporate_actions.build_actions(recorded, history)
            .frame.filter(
                pl.col("kind").is_in(corporate_actions.FACTOR_KINDS)
                & (pl.col("status") == corporate_actions.APPLIED)
                & (pl.col("ex_date") <= day)
            )
            .select("symbol", "ex_date")
        )
        none = recorded.filter(pl.col("purpose").str.strip_chars().str.to_uppercase() == NO_ACTION)
        said_none = set(none.select("symbol", "ex_date").iter_rows())
        window = corporate_actions.RECORDED_WINDOW_DAYS
        replaced = [(symbol, ex, window) for symbol, ex in splits.iter_rows()]
        replaced += [(symbol, ex, 0) for symbol, ex in said_none]
        keep = [
            not any(
                abs((ex - other).days) <= days
                and any(symbol in found and filed in found for found in aliases.values())
                for filed, other, days in replaced
            )
            for symbol, ex in actions.select("symbol", "ex_date").iter_rows()
        ]
        nse = actions.filter(pl.Series(keep, dtype=pl.Boolean) & ~ours)
        return pl.concat([nse, recorded]), said_none

    def _merged(self, symbols: frozenset[str], day: date) -> frozenset[str]:
        """Those the security master knew on `day` to be merged. Unknown is "not merged", which
        marks a name that stops trading down: the cautious reading."""
        _require_caller("_merged")
        folder = self.data_dir / "reference" / "security_master"
        history = self._history()
        if history is None:
            return frozenset()
        try:
            master = security_master.Master(
                securities=pl.read_parquet(folder / "securities.parquet"),
                symbol_history=history,
                name_history=pl.read_parquet(folder / "name_history.parquet"),
                links=pl.DataFrame(),
                unresolved=pl.DataFrame(),
                stats={},
                component={},
            )
            known = security_master.securities_as_of(master, day)
        except _READ_ERRORS as error:
            self.alert(f"merged securities unknown: {error}")
            return frozenset()
        gone = set(known.filter(pl.col("status") == "merged")["security_id"])
        spells = security_master.history_as_of(history, day).sort("valid_from")
        latest = dict(zip(spells["symbol"], spells["security_id"], strict=True))
        return frozenset(s for s in symbols if latest.get(s) in gone)

    # -- the protocol ---------------------------------------------------------------------------

    def session(self, day: date, symbols: frozenset[str]) -> SessionData:
        """The bars of `day`. Booking a session cannot be undone, so it raises rather than guess
        about a name held or with a resting order; another name with bad data gets no bar."""
        _require_caller("session")
        names = self._names(symbols)
        self._asked[day] = names
        found = close_verification(self.data_dir, day, names)
        actions = _actions_covering(self.data_dir, day, self.calendar)
        prices, factors, none_days = self._adjusted(names, day, actions)
        today = {r["symbol"]: r for r in prices.filter(pl.col("date") == day).to_dicts()}
        missing = sorted(symbols - set(today))
        if not today or (missing and not found.official_day):
            raise InputsUnavailable(
                f"no prices held for {day} ({', '.join(missing) or 'any name'}), and no official "
                "file says they did not trade"
            )
        bars = {}
        for symbol, row in today.items():
            if not all(_usable(row[c]) for c in _PRICES):
                if symbol in symbols:
                    raise InputsUnavailable(f"{symbol}: bad prices on {day}")
                self.alert(f"{symbol}: bad prices on {day}, left out")
                continue
            own = prices.filter((pl.col("symbol") == symbol) & (pl.col("date") < day))
            ratio = Decimal(1)
            previous = date.min
            if not own.is_empty():
                previous, factor = own["date"][-1], own["adj_factor"][-1]
                if not math.isclose(factor, 1.0, rel_tol=1e-9):
                    ratio = Decimal(str(round(1 / factor, 10)))
            due = factors.filter(
                (pl.col("symbol") == symbol)
                & (pl.col("ex_date") > previous)
                & (pl.col("ex_date") <= day)
            )
            if symbol in symbols:
                unread = due.filter(
                    (pl.col("status") == corporate_actions.REJECTED)
                    & (pl.col("reason") != corporate_actions.MISDATED)
                    # a bonus of preference shares, debentures or DVRs leaves the shares alone
                    & ~pl.col("reason").str.starts_with("bonus of ")
                )
                if not unread.is_empty():
                    raise InputsUnavailable(
                        f"{symbol}: a split or bonus on {unread['ex_date'][0]} cannot be read "
                        f"({unread['reason'][0]}); record it in "
                        f"{corporate_actions.RECORDED_FILE.name}"
                    )
            if symbol in symbols and not own.is_empty():
                applied = due.filter(pl.col("status") == corporate_actions.APPLIED)["ex_date"]
                doubt = _disbelief(
                    symbol,
                    (own["close"][-1], row["close"]),
                    ratio,
                    sorted(set(applied.to_list())) or [day],
                    any(previous < d <= day for d in none_days[symbol]),
                )
                if doubt:
                    raise InputsUnavailable(doubt)
            isins = own["isin"].drop_nulls()
            isin = row["isin"] or (isins[-1] if not isins.is_empty() else symbol)
            opened, high, low, close = (_money(row[c]) for c in _PRICES)
            bars[symbol] = DayBar(isin, opened, high, low, close, ratio)
        check = CloseCheck(day, names, dict(found.unverified))
        return SessionData(day, bars, check, self._merged(symbols, day))

    def atr(self, day: date) -> dict[str, float]:
        """For the names of `day`'s session, in that day's prices."""
        _require_caller("atr")
        names = self._asked.get(day, self._names(frozenset()))
        actions = _actions_covering(self.data_dir, day, self.calendar)
        return self._atr(self._adjusted(names, day, actions)[0])

    def _atr(self, prices: pl.DataFrame) -> dict[str, float]:
        out = {}
        for (symbol,), own in prices.group_by("symbol"):
            bars = own.select(
                "date",
                pl.col("adj_high").alias("high"),
                pl.col("adj_low").alias("low"),
                pl.col("adj_close").alias("close"),
            )
            try:
                value = average_true_range(bars, self.config.disaster_stop.atr_days)
            except ValueError as error:
                self.alert(f"no ATR for {symbol}: {error}")
                continue
            if value is not None:
                out[str(symbol)] = value
        return out

    def context(
        self, last_session: date, trade_date: date, symbols: frozenset[str]
    ) -> MarketContext:
        """The evening of `last_session`. `symbols` are the holdings and resting orders."""
        _require_caller("context")
        due = ex_dates(self.data_dir, trade_date, self.calendar)
        names = self._names(symbols)
        shares = names - self.etfs
        actions = _actions_covering(self.data_dir, trade_date, self.calendar, before=trade_date)
        prices = self._adjusted(names, last_session, actions)[0]
        check = close_check(self.data_dir, last_session, names)
        quotes = {
            r["symbol"]: gate.Quote(_money(r["close"]), last_session)
            for r in prices.filter(pl.col("date") == last_session).to_dicts()
            if _usable(r["close"])
        }
        unchecked = None
        if quotes:  # with no price at all for the session, nothing is known about it
            try:
                sessions = [
                    _back(self.calendar, last_session, n) for n in reversed(range(UNCHECKED_LIMIT))
                ]
                unchecked = unchecked_sessions(self.data_dir, sessions, symbols)
            except CalendarError as error:
                self.alert(f"unchecked sessions unknown: {error}")
        stuck = {s for s in symbols - {self.safe} if s not in quotes or check.reason(s)}
        return MarketContext(
            trade_date=trade_date,
            last_session=last_session,
            pending_sessions=self.pending_sessions,
            unchecked_sessions=unchecked,
            quotes=quotes,
            instruments=self._instruments(names, last_session),
            flags=self._flags(trade_date, shares),
            atr=self._atr(prices),
            covariance=self._covariance(prices, names - {self.safe}, last_session, stuck),
            check=check,
            running_share=self.running_share,
            bands=self._bands(trade_date),
            ex_dates=due,
        )

    def _instruments(self, names: frozenset[str], day: date) -> dict[str, gate.Instrument]:
        _require_caller("_instruments")
        history = self._history()
        labels = None
        if history is not None:
            try:
                labels = sectors.load(self.data_dir, history)
            except (sectors.SectorError, *_READ_ERRORS) as error:
                self.alert(f"sectors unknown: {error}")
        out = {}
        for name in names:
            if name in self.etfs:
                cap = None if name == self.safe else self.running_share
                out[name] = gate.Instrument("etf", None, cap)
            else:
                out[name] = gate.Instrument("share", labels.of(name, day) if labels else None)
        return out

    def _flags(self, trade_date: date, shares: frozenset[str]) -> gate.FlagCheck | None:
        """A share the snapshot does not list is left out of the check, so the gate reads it as
        unknown; anything else wrong leaves every flag unknown."""
        _require_caller("_flags")
        try:
            flags = risk_flags.load(self.data_dir)
            asked = set(shares)
            while True:
                try:
                    flagged = risk_flags.flagged_symbols(
                        flags,
                        trade_date,
                        set(gate.BLOCKING_FLAGS),
                        universe=asked,
                        next_session=self.calendar.next_session,
                        previous_session=self.calendar.previous_session,
                    )
                    break
                except risk_flags.UnknownSymbols as unknown:
                    self.alert(str(unknown))
                    asked -= unknown.symbols
        except (risk_flags.FlagsUnavailable, risk_flags.RiskFlagError, *_READ_ERRORS) as error:
            self.alert(f"risk flags unknown: {error}")
            return None
        return gate.FlagCheck(trade_date, gate.BLOCKING_FLAGS, frozenset(asked), frozenset(flagged))

    def _bands(self, trade_date: date) -> dict[str, Decimal]:
        _require_caller("_bands")
        try:
            return price_bands.load(self.data_dir, trade_date)
        except (price_bands.PriceBandError, *_READ_ERRORS) as error:
            self.alert(f"price bands unknown: {error}")
            return {}

    def _covariance(
        self, prices: pl.DataFrame, names: frozenset[str], day: date, stuck: set[str]
    ) -> gate.Covariance | None:
        """The backtest's estimate, with each stuck holding at its volatility as of its last
        priced session before `day`."""
        config = PortfolioConfig.load()
        frame = prices.filter(pl.col("symbol").is_in(sorted(names))).select(
            "symbol", "date", "adj_close"
        )
        usable = (pl.col("adj_close").is_finite() & (pl.col("adj_close") > 0)).fill_null(False)
        broken = set(frame.filter(~usable)["symbol"])
        if broken:  # one bad price must cost that name its estimate, not every name's
            self.alert(f"no volatility estimate, bad prices: {', '.join(sorted(broken))}")
            names = names - broken
            frame = frame.filter(~pl.col("symbol").is_in(sorted(broken)))
        unpriced = frozenset(names) - set(frame.filter(pl.col("date") == day)["symbol"])
        try:
            found, matrix = ewma_covariance(
                frame, sorted(names), known_after(day), config, unpriced=unpriced
            )
            held = {}
            for symbol in sorted(stuck & names):
                own = frame.filter((pl.col("symbol") == symbol) & (pl.col("date") < day))
                last = own["date"].max()
                if not isinstance(last, date):
                    continue
                one, variance = ewma_covariance(own, [symbol], known_after(last), config)
                if one:
                    held[symbol] = float(variance[0][0])
        except ValueError as error:
            self.alert(f"no covariance: {error}")
            return None
        # a stuck name with no earlier estimate is left out, so the gate reads it as unestimated
        keep = [i for i, s in enumerate(found) if s not in stuck or s in held]
        rows = [[float(matrix[i][j]) for j in keep] for i in keep]
        found, rows = with_stuck(
            [found[i] for i in keep], rows, {s: v for s, v in held.items() if s in found}
        )
        return gate.Covariance(day, tuple(found), tuple(tuple(row) for row in rows))
