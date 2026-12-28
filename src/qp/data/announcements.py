"""NSE corporate announcements and the news tables (P0-17, ADR 0016 schema, ADR 0018).

Filings come from NSE's own feed, one paced request per date range (ADR 0017). Rows are
insert-only. Two clocks are kept apart: `published_at` is when NSE disseminated the filing,
`ingested_at` is when we first saw it. A feature is visible at time t only if both the filing and
our reading of it existed by t (`features_as_of`).

Times are stored as naive UTC.
"""

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import astuple, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self

import duckdb

from qp.data.calendar import IST
from qp.validation import guard

log = logging.getLogger("qp.daily")

SOURCE: Final = "nse_announcements"
URL: Final = "https://www.nseindia.in/api/corporate-announcements?index=equities"
# 819 rows came back for two days (2026-12-13), with no cap seen. Far above that, treat the
# answer as possibly cut and refuse it.
ROW_LIMIT: Final = 5000
CLOCK_SKEW: Final = timedelta(minutes=10)
MAX_BAD_ROWS: Final = 3  # rows out of range or dated after receipt that are dropped alone
BAD_FRACTION: Final = 20  # ... or one in this many, if that is more

# Filings that carry no news. A denylist: an unknown category is read.
ROUTINE: Final = frozenset(
    {
        "copy of newspaper publication",
        "analysts/institutional investor meet/con. call updates",
        "trading window",
        "trading window-xbrl",
        "loss/duplicate share certificate",
        "certificate under sebi (depositories and participants) regulations, 2018",
        "esop/esos/esps",
        "shareholders meeting",
        "investor presentation",
        "enforcement/recovery-proceedings",  # SEBI recovery notices against small private firms
    }
)

SCHEMA: Final = """
create table if not exists raw_announcements (
    source varchar, source_id varchar, symbol varchar, isin varchar, category varchar,
    subject varchar, text varchar, attachment_url varchar, published_at timestamp,
    published_at_precision varchar, ingested_at timestamp, content_sha256 varchar,
    primary key (source, source_id, content_sha256));
create table if not exists news_features (
    source_id varchar, content_sha256 varchar, prompt_version varchar, model_id varchar,
    computed_at timestamp, features varchar,
    primary key (source_id, content_sha256, prompt_version));
create table if not exists collected (through date, at_utc timestamp);
create table if not exists research_notes (
    session date, prompt_version varchar, model_id varchar, computed_at timestamp,
    body varchar, primary key (session, prompt_version));
create table if not exists news_runs (
    session date, ran_at timestamp, status varchar, detail varchar);
create table if not exists read_calls (day date, at_utc timestamp, symbol varchar);
"""


class AnnouncementError(Exception):
    """The feed's answer could not be trusted; nothing from it was stored."""


@dataclass(frozen=True)
class Announcement:
    source: str
    source_id: str
    symbol: str
    isin: str
    category: str
    subject: str
    text: str
    attachment_url: str
    published_at: datetime
    published_at_precision: str
    ingested_at: datetime
    content_sha256: str


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def _clean(value: object) -> str:
    text = " ".join(str(value or "").split())
    return "" if text in {"None", "-"} else text


def _row(entry: dict[str, Any], ingested: datetime) -> Announcement:
    source_id, symbol = _clean(entry.get("seq_id")), _clean(entry.get("symbol"))
    stamp = _clean(entry.get("exchdisstime"))
    if not source_id or not symbol:
        raise AnnouncementError(f"a row lacks its id or symbol: {sorted(entry)[:8]}")
    precision = "second"
    if stamp:
        try:
            published = _utc(datetime.strptime(stamp, "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST))
        except ValueError as error:
            raise AnnouncementError(f"{source_id}: unreadable time {stamp!r}") from error
    else:  # no dissemination time: all we can claim is that it was public when we got it
        published, precision = ingested, "ingested"
    category, body = _clean(entry.get("desc")), _clean(entry.get("attchmntText"))
    return Announcement(
        source=SOURCE,
        source_id=source_id,
        symbol=symbol,
        isin=_clean(entry.get("sm_isin")),
        category=category,
        subject=_clean(entry.get("sm_name")),
        text=body,
        attachment_url=_clean(entry.get("attchmntFile")),
        published_at=published,
        published_at_precision=precision,
        ingested_at=ingested,
        content_sha256=hashlib.sha256(f"{symbol}|{category}|{body}".encode()).hexdigest(),
    )


def fetch(
    transport: Any,
    start: date,
    end: date,
    *,
    now: Callable[[], datetime],
    keep: Path | None = None,
) -> list[Announcement]:
    """One request for `start`..`end` inclusive. The whole answer is refused if it is not a
    list, looks cut, or holds a row outside the range or from the future."""
    url = f"{URL}&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}"
    payload = transport.get_json(url)
    received = now()  # after the paced request, so it is never before we actually had the rows
    if keep is not None:
        keep.mkdir(parents=True, exist_ok=True)
        name = f"{start:%Y%m%d}-{end:%Y%m%d}-{received:%Y%m%dT%H%M%S}.json"
        (keep / name).write_text(json.dumps(payload), encoding="utf-8")
    if not isinstance(payload, list):
        raise AnnouncementError("the answer is not a list (shape change?)")
    if len(payload) >= ROW_LIMIT:
        raise AnnouncementError(f"{len(payload)} rows: at the limit, so it may be cut")
    ingested = _utc(received)
    rows = [_row(entry, ingested) for entry in payload]
    good: list[Announcement] = []
    for row in rows:
        day = row.published_at.replace(tzinfo=UTC).astimezone(IST).date()
        # dissemination can follow submission past midnight, hence one day of slack at the end
        outside = not start <= day <= end + timedelta(days=1)
        if not outside and row.published_at <= ingested + CLOCK_SKEW:
            good.append(row)
    # A few odd rows are dropped alone: refusing the whole answer would stall collection until
    # its look-back ran out and lost days. Many odd rows mean the answer cannot be trusted.
    bad = len(rows) - len(good)
    if bad:
        log.warning(
            "dropped %d of %d rows outside %s..%s or dated in the future",
            bad,
            len(rows),
            start,
            end,
        )
    if bad and (not good or bad > len(good) or bad > max(MAX_BAD_ROWS, len(rows) // BAD_FRACTION)):
        raise AnnouncementError(f"{bad} of {len(rows)} rows are outside {start}..{end} or future")
    return good


class NewsStore:
    """The news tables inside `state.duckdb`. Only the daily run writes them."""

    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        """Only the daily run opens this for writing; readers pass `read_only=True`."""
        self._con = duckdb.connect(str(path), read_only=read_only)
        if not read_only:
            self._con.execute(SCHEMA)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._con.close()

    def _count(self, table: str) -> int:
        row = self._con.execute(f"select count(*) from {table}").fetchone()  # noqa: S608
        return int(row[0]) if row else 0

    def add(self, rows: Sequence[Announcement]) -> int:
        """Insert what is new. A stored row is never changed, so `ingested_at` is set once."""
        before = self._count("raw_announcements")
        if rows:
            self._con.executemany(
                "insert into raw_announcements values (?,?,?,?,?,?,?,?,?,?,?,?) "
                "on conflict do nothing",
                [list(astuple(row)) for row in rows],
            )
        return self._count("raw_announcements") - before

    def unread(
        self, symbols: Sequence[str], since: date, prompt_version: str, limit: int
    ) -> list[dict[str, str]]:
        """Non-routine filings for `symbols` not yet read by this prompt, newest first. A company
        with a filing still unread after a call for it (the call failed or skipped it) goes to the
        back with all its filings, the longest-waiting attempt first, so companies that always fail
        cannot hold up the queue, even when they file again."""
        guard.require_operational("unread filings")
        cursor = self._con.execute(
            """
            with waiting as (
            select source_id, symbol, category, text, content_sha256, published_at, ingested_at
            from raw_announcements r
            where list_contains(?, symbol) and not list_contains(?, lower(category))
              and published_at >= ?
            qualify row_number() over (partition by source_id order by ingested_at desc) = 1
              -- the newest version of a filing is read again if its text changed
              and not exists (select 1 from news_features f
                              where f.source_id = r.source_id
                                and f.content_sha256 = r.content_sha256
                                and f.prompt_version = ?)
            ), tried as (
            select *, (select max(c.at_utc) from read_calls c
                       where c.symbol = w.symbol and c.at_utc >= w.ingested_at) as tried_at
            from waiting w
            )
            select source_id, symbol, category, text, content_sha256 from tried
            order by max(tried_at) over (partition by symbol) asc nulls first,
                     published_at desc, source_id
            limit ?
            """,
            [
                list(symbols),
                sorted(ROUTINE),
                _utc(datetime.combine(since, datetime.min.time(), IST)),
                prompt_version,
                limit,
            ],
        )
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def add_features(
        self,
        batch: Sequence[dict[str, str]],
        features: dict[str, dict[str, Any]],
        *,
        prompt_version: str,
        model_id: str,
        now: datetime,
    ) -> None:
        for filing in batch:
            if (body := features.get(filing["source_id"])) is None:
                continue
            self._con.execute(
                "insert into news_features values (?,?,?,?,?,?) on conflict do nothing",
                [
                    filing["source_id"],
                    filing["content_sha256"],
                    prompt_version,
                    model_id,
                    _utc(now),
                    json.dumps(body, sort_keys=True),
                ],
            )

    def record_read_call(self, symbol: str, now: datetime) -> None:
        """Count a filing-reading call before it is made, so a failed one counts too."""
        day = now.astimezone(IST).date()
        self._con.execute("insert into read_calls values (?, ?, ?)", [day, _utc(now), symbol])

    def read_calls_on(self, day: date) -> int:
        """Filing-reading calls made on this IST day, over all runs."""
        row = self._con.execute("select count(*) from read_calls where day = ?", [day]).fetchone()
        return int(row[0]) if row else 0

    def research_as_of(self, moment: datetime, prompt_version: str) -> list[dict[str, Any]]:
        """Research notes a decision at `moment` could have used: those already computed, whatever
        session they describe. Oldest session first. For live and paper use; research may not load
        holdout news."""
        if moment.astimezone(IST).date() >= guard.holdout_start():
            guard.require_operational("research_as_of")
        rows = self._con.execute(
            """
            select session, computed_at, body from research_notes
            where prompt_version = ? and computed_at <= ?
            order by session, computed_at
            """,
            [prompt_version, _utc(moment)],
        ).fetchall()
        return [{"session": s, "computed_at": c, **json.loads(b)} for s, c, b in rows]

    def features_as_of(self, moment: datetime, prompt_version: str) -> list[dict[str, Any]]:
        """Features a decision at `moment` could have used: the filing was out and we had already
        read it. For live and paper use; research may not load holdout news."""
        if moment.astimezone(IST).date() >= guard.holdout_start():
            guard.require_operational("features_as_of")
        at = _utc(moment)
        rows = self._con.execute(
            """
            select r.symbol, r.source_id, r.published_at, f.computed_at, f.features
            from news_features f join raw_announcements r using (source_id, content_sha256)
            where f.prompt_version = ? and f.computed_at <= ?
              and r.published_at <= ? and r.ingested_at <= ?
            qualify row_number() over (partition by r.source_id order by r.ingested_at desc) = 1
            order by r.published_at, r.source_id
            """,
            [prompt_version, at, at, at],
        ).fetchall()
        return [
            {"symbol": s, "source_id": i, "published_at": p, "computed_at": c, **json.loads(f)}
            for s, i, p, c, f in rows
        ]

    def collected_through(self) -> date | None:
        row = self._con.execute("select max(through) from collected").fetchone()
        return row[0] if row else None

    def last_attempt_at(self) -> datetime | None:
        """When news collection was last tried, successful or not, as naive UTC."""
        row = self._con.execute(
            "select max(ran_at) from news_runs where detail like 'collect:%'"
        ).fetchone()
        return row[0] if row else None

    def mark_collected(self, through: date, now: datetime) -> None:
        self._con.execute("insert into collected values (?, ?)", [through, _utc(now)])

    def has_research(self, session: date, prompt_version: str) -> bool:
        return (
            self._con.execute(
                "select 1 from research_notes where session = ? and prompt_version = ?",
                [session, prompt_version],
            ).fetchone()
            is not None
        )

    def add_research(
        self, session: date, body: dict[str, Any], *, prompt_version: str, model_id: str,
        now: datetime,
    ) -> None:  # fmt: skip
        self._con.execute(
            "insert into research_notes values (?,?,?,?,?) on conflict do nothing",
            [session, prompt_version, model_id, _utc(now), json.dumps(body)],
        )

    def record_run(self, session: date, status: str, detail: str, now: datetime) -> None:
        self._con.execute(
            "insert into news_runs values (?,?,?,?)", [session, _utc(now), status, detail]
        )
