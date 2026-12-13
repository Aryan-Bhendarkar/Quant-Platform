"""NSE corporate announcements and the news tables (P0-17, ADR 0016 schema, ADR 0018).

Filings come from NSE's own feed, one paced request per date range (ADR 0017). Rows are
insert-only. Two clocks are kept apart: `published_at` is when NSE disseminated the filing,
`ingested_at` is when we first saw it. A feature is visible at time t only if both the filing and
our reading of it existed by t (`features_as_of`).

Times are stored as naive UTC.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self

import duckdb

from qp.data.calendar import IST

SOURCE: Final = "nse_announcements"
URL: Final = "https://www.nseindia.in/api/corporate-announcements?index=equities"
# 819 rows came back for two days (2026-12-13), with no cap seen. Far above that, treat the
# answer as possibly cut and refuse it.
ROW_LIMIT: Final = 5000
CLOCK_SKEW: Final = timedelta(minutes=10)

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
    }
)

SCHEMA: Final = """
create table if not exists raw_announcements (
    source varchar, source_id varchar, symbol varchar, isin varchar, category varchar,
    subject varchar, text varchar, attachment_url varchar, published_at timestamp,
    published_at_precision varchar, ingested_at timestamp, content_sha256 varchar,
    primary key (source, source_id, content_sha256));
create table if not exists news_features (
    source_id varchar, prompt_version varchar, model_id varchar, computed_at timestamp,
    features varchar, primary key (source_id, prompt_version));
create table if not exists research_notes (
    session date, prompt_version varchar, model_id varchar, computed_at timestamp,
    body varchar, primary key (session, prompt_version));
create table if not exists news_runs (
    session date, ran_at timestamp, status varchar, detail varchar);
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
    stamp = _clean(entry.get("exchdisstime")) or _clean(entry.get("an_dt"))
    if not source_id or not symbol or not stamp:
        raise AnnouncementError(f"a row lacks its id, symbol or time: {sorted(entry)[:8]}")
    try:
        published = datetime.strptime(stamp, "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
    except ValueError as error:
        raise AnnouncementError(f"{source_id}: unreadable time {stamp!r}") from error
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
        published_at=_utc(published),
        published_at_precision="second",
        ingested_at=ingested,
        content_sha256=hashlib.sha256(f"{symbol}|{category}|{body}".encode()).hexdigest(),
    )


def fetch(transport: Any, start: date, end: date, *, now: datetime) -> list[Announcement]:
    """One request for `start`..`end` inclusive. The whole answer is refused if it is not a
    list, looks cut, or holds a row outside the range or from the future."""
    url = f"{URL}&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}"
    payload = transport.get_json(url)
    if not isinstance(payload, list):
        raise AnnouncementError("the answer is not a list (shape change?)")
    if len(payload) >= ROW_LIMIT:
        raise AnnouncementError(f"{len(payload)} rows: at the limit, so it may be cut")
    ingested = _utc(now)
    rows = [_row(entry, ingested) for entry in payload]
    for row in rows:
        day = row.published_at.replace(tzinfo=UTC).astimezone(IST).date()
        # dissemination can follow submission past midnight, hence one day of slack at the end
        if not start <= day <= end + timedelta(days=1):
            raise AnnouncementError(f"{row.source_id}: dated {day}, outside {start}..{end}")
        if row.published_at > ingested + CLOCK_SKEW:
            raise AnnouncementError(f"{row.source_id}: published after we received it")
    return rows


class NewsStore:
    """The news tables inside `state.duckdb`. Only the daily run writes them."""

    def __init__(self, path: Path) -> None:
        self._con = duckdb.connect(str(path))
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
        """Newest non-routine filings for `symbols` not yet read by this prompt."""
        cursor = self._con.execute(
            """
            select source_id, symbol, category, text from raw_announcements r
            where list_contains(?, symbol) and not list_contains(?, lower(category))
              and published_at >= ?
              and not exists (select 1 from news_features f
                              where f.source_id = r.source_id and f.prompt_version = ?)
            qualify row_number() over (partition by source_id order by ingested_at desc) = 1
            order by published_at desc, source_id limit ?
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
        features: dict[str, dict[str, Any]],
        *,
        prompt_version: str,
        model_id: str,
        now: datetime,
    ) -> None:
        for source_id, body in features.items():
            self._con.execute(
                "insert into news_features values (?,?,?,?,?) on conflict do nothing",
                [source_id, prompt_version, model_id, _utc(now), json.dumps(body, sort_keys=True)],
            )

    def features_as_of(self, moment: datetime, prompt_version: str) -> list[dict[str, Any]]:
        """Features a decision at `moment` could have used: the filing was out and we had already
        read it. For live and paper use; research may not load holdout news."""
        at = _utc(moment)
        rows = self._con.execute(
            """
            select r.symbol, r.source_id, r.published_at, f.computed_at, f.features
            from news_features f join raw_announcements r using (source_id)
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
