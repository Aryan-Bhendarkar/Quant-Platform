"""RBI press releases and SEBI's feed as market-wide news (P0-17, ADR 0018 clause 2).

Both are official regulator RSS feeds, free, and fetched once a day with an honest user agent.
Terms read 2026-12-17: RBI's copyright policy allows accurate reproduction with the RBI named as
the source; SEBI's robots.txt allows all paths and its feed is public. Rows are stored in the same
insert-only table as NSE filings, under the symbol `MARKET`, so one reading step covers both.

Two rules carried over from the NSE feed:
- A refusal (401/403/429/451) is a stop: it is remembered by the caller and never retried around.
- A document that is not the expected feed is refused whole, because a block page can arrive as
  an HTTP 200. Single bad items are dropped and counted instead.

Times are stored as naive UTC. SEBI gives a date, not a time, so its items are claimed to be public
only from the end of that day (or from when we first saw them, if that is earlier): never earlier
than they could be known.
"""

import hashlib
import html
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET  # DOCTYPE and ENTITY are refused before parsing
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import monotonic
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

from qp.data.announcements import CLOCK_SKEW, Announcement, AnnouncementError
from qp.data.calendar import IST
from qp.data.nse_web import USER_AGENT

MARKET: Final = "MARKET"
MAX_BYTES: Final = 5_000_000
TIMEOUT_SECONDS: Final = 30  # per socket operation
TOTAL_SECONDS: Final = 60  # for the whole download, however slowly it drips
TEXT_LIMIT: Final = 2000
BLOCK_CODES: Final = frozenset({401, 403, 429, 451})


class FeedBlockedError(Exception):
    """A feed refused us. Stop; do not retry around it."""


@dataclass(frozen=True)
class FeedSpec:
    url: str
    host: str


FEEDS: Final = {
    "rbi_press_releases": FeedSpec(
        "https://www.rbi.org.in/pressreleases_rss.xml", "www.rbi.org.in"
    ),
    "sebi_rss": FeedSpec("https://www.sebi.gov.in/sebirss.xml", "www.sebi.gov.in"),
}


def _text(markup: str | None) -> str:
    """Plain text. Tags are removed, entities decoded, and tags that decoding reveals removed
    too, so `&lt;script&gt;` does not reach the model as markup."""
    stripped = re.sub(r"<[^>]+>", " ", markup or "")
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(stripped)).split())


def _items(body: bytes) -> list[ET.Element]:
    body = body.removeprefix(b"\xef\xbb\xbf").lstrip()  # RBI sends a UTF-8 byte-order mark
    if not body.startswith((b"<?xml", b"<rss")):  # also rules out UTF-16, which hides a DOCTYPE
        raise AnnouncementError("the answer does not start like an RSS feed")
    if b"<!doctype" in body.lower() or b"<!entity" in body.lower():
        raise AnnouncementError("the feed carries a DOCTYPE or ENTITY, which a feed never needs")
    try:
        root = ET.fromstring(body)  # noqa: S314 (entities refused above)
    except ET.ParseError as error:
        raise AnnouncementError(f"the answer is not XML: {error}") from error
    if root.tag != "rss":
        raise AnnouncementError(f"the answer is not an RSS feed (root {root.tag!r})")
    return root.findall("./channel/item")


def _row(
    source: str, *, source_id: str, category: str, subject: str, title: str, body: str,
    link: str, published: datetime, precision: str, ingested: datetime,
) -> Announcement | None:  # fmt: skip
    if not source_id or not title or published > ingested + CLOCK_SKEW:
        return None  # an item we cannot place, or one dated after we received it
    text = f"{title}. {body}" if body and body != title else title
    text = text[:TEXT_LIMIT]
    return Announcement(
        source=source, source_id=source_id, symbol=MARKET, isin="", category=category,
        subject=subject, text=text, attachment_url=link, published_at=published,
        published_at_precision=precision, ingested_at=ingested,
        content_sha256=hashlib.sha256(f"{MARKET}|{category}|{text}".encode()).hexdigest(),
    )  # fmt: skip


def parse_rbi(body: bytes, ingested: datetime) -> list[Announcement]:
    rows: list[Announcement] = []
    for item in _items(body):
        link = (item.findtext("link") or "").strip()
        ids = parse_qs(urlsplit(link).query).get("prid", [""])
        try:
            stamp = parsedate_to_datetime((item.findtext("pubDate") or "").strip())
        except (TypeError, ValueError):
            continue
        if stamp.tzinfo is None:  # RBI sends IST without saying so; a stated zone is honoured
            stamp = stamp.replace(tzinfo=IST)
        published = stamp.astimezone(UTC).replace(tzinfo=None)
        row = _row(
            "rbi_press_releases",
            source_id=f"rbi:{ids[0]}" if ids[0] else "",
            category="press release",
            subject="Reserve Bank of India", title=_text(item.findtext("title")),
            body=_text(item.findtext("description")), link=link, published=published,
            precision="second", ingested=ingested,
        )  # fmt: skip
        if row:
            rows.append(row)
    return rows


def parse_sebi(body: bytes, ingested: datetime) -> list[Announcement]:
    rows: list[Announcement] = []
    for item in _items(body):
        link = (item.findtext("link") or "").strip()
        found = re.search(r"_(\d+)\.html$", link)
        try:
            day = datetime.strptime((item.findtext("pubDate") or "").strip(), "%d %b, %Y %z")
        except ValueError:
            continue
        end_of_day = datetime.combine(day.astimezone(IST).date(), time(23, 59, 59), IST)
        published = min(end_of_day.astimezone(UTC).replace(tzinfo=None), ingested)
        parts = [p for p in urlsplit(link).path.split("/") if p]
        row = _row(
            "sebi_rss", source_id=f"sebi:{found.group(1)}" if found else "",
            category="/".join(parts[:2]).lower(), subject="Securities and Exchange Board of India",
            title=_text(item.findtext("title")), body=_text(item.findtext("description")),
            link=link, published=published, precision="date", ingested=ingested,
        )  # fmt: skip
        if row:
            rows.append(row)
    return rows


PARSERS: Final[dict[str, Callable[[bytes, datetime], list[Announcement]]]] = {
    "rbi_press_releases": parse_rbi,
    "sebi_rss": parse_sebi,
}


class _SameHost(urllib.request.HTTPRedirectHandler):
    """A feed may move within its own host over https; anything else could be a block page."""

    def redirect_request(  # noqa: PLR0917 (urllib's signature)
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        target = urlsplit(newurl)
        if target.scheme != "https" or target.hostname != urlsplit(req.full_url).hostname:
            raise urllib.error.HTTPError(
                newurl, 451, f"redirected to {target.scheme}://{target.hostname}", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER: Final = urllib.request.build_opener(_SameHost)


def download(url: str) -> bytes:
    """GET one feed. Only the two known hosts, only https, size-capped."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(f"{url}: https only")
    if parts.hostname not in {spec.host for spec in FEEDS.values()}:
        raise ValueError(f"{url}: host is not a known feed host")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    stop = monotonic() + TOTAL_SECONDS
    chunks: list[bytes] = []
    size = 0
    with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
        while chunk := response.read1(8192):  # small, so the clock below is checked often
            size += len(chunk)
            if size > MAX_BYTES:
                raise AnnouncementError(f"{url}: more than {MAX_BYTES} bytes")
            if monotonic() > stop:
                raise AnnouncementError(f"{url}: not finished in {TOTAL_SECONDS} s")
            chunks.append(chunk)
    return b"".join(chunks)


def fetch(
    name: str, get: Callable[[str], bytes], *, now: Callable[[], datetime], keep: Path
) -> tuple[list[Announcement], int]:
    """One request. Returns the rows and how many items were dropped (no id, no time, future)."""
    spec = FEEDS[name]
    try:
        body = get(spec.url)
    except urllib.error.HTTPError as error:
        if error.code in BLOCK_CODES:
            raise FeedBlockedError(f"{name}: HTTP {error.code}") from error
        raise
    received = now()
    keep.mkdir(parents=True, exist_ok=True)
    (keep / f"{received:%Y%m%dT%H%M%S}.xml").write_bytes(body)
    ingested = received.astimezone(UTC).replace(tzinfo=None)
    try:
        rows = PARSERS[name](body, ingested)
    except AnnouncementError as error:
        if body.lstrip()[:15].lower().startswith((b"<html", b"<!doctype html")):
            # a block or captcha page can arrive as HTTP 200: that is a stop, not a glitch
            raise FeedBlockedError(f"{name}: an HTML page instead of the feed") from error
        raise
    total = len(_items(body))
    if total and not rows:
        raise AnnouncementError(f"{name}: all {total} items were unreadable (format change?)")
    return rows, total - len(rows)
