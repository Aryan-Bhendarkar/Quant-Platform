"""P0-17: RBI and SEBI feeds as market-wide news, stored beside the NSE filings."""

import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from qp.data import announcements as ann
from qp.data import regulator_feeds as feeds
from qp.data.calendar import IST

NOW = datetime(2026, 12, 17, 19, 30, tzinfo=IST)

RBI = b"""<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>RBI</title>
<item><title><![CDATA[Repo rate unchanged]]></title>
<description><![CDATA[<table><tr><td><p>The MPC kept the <b>repo rate</b> at 5.25%.</p>
</td></tr></table>]]></description>
<link>https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64206</link>
<pubDate>Wed, 16 Dec 2026 17:40:00</pubDate></item>
<item><title>No stamp</title><description>x</description>
<link>https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64207</link></item>
</channel></rss>"""

SEBI = b"""<?xml version="1.0" encoding="UTF-8" standalone="no"?><rss version="2.0"><channel>
<lastBuildDate>17 Dec 2026 08:00:05</lastBuildDate>
<item><title>Framework for Electronic Gold Receipts</title><description>Framework text</description>
<link>https://www.sebi.gov.in/legal/circulars/dec-2026/framework-for-egr_106309.html</link>
<pubDate>16 Dec, 2026 +0530</pubDate></item>
<item><title>Release Order against Some Private Limited</title>
<description>Release Order</description>
<link>https://www.sebi.gov.in/enforcement/recovery-proceedings/dec-2026/release_106310.html</link>
<pubDate>16 Dec, 2026 +0530</pubDate></item>
</channel></rss>"""


def ingested() -> datetime:
    return NOW.astimezone(UTC).replace(tzinfo=None)


def test_rbi_rows_carry_a_second_precision_time_and_clean_text() -> None:
    rows = feeds.parse_rbi(RBI, ingested())
    assert [row.source_id for row in rows] == ["rbi:64206"]  # the item with no time is dropped
    row = rows[0]
    assert row.symbol == feeds.MARKET and row.source == "rbi_press_releases"
    assert row.published_at == datetime(2026, 12, 16, 12, 10)  # noqa: DTZ001 (naive UTC)
    assert row.published_at_precision == "second"
    assert row.text == "Repo rate unchanged. The MPC kept the repo rate at 5.25%."


def test_sebi_date_only_stamp_is_claimed_no_earlier_than_it_could_be_known() -> None:
    rows = feeds.parse_sebi(SEBI, ingested())
    assert [row.source_id for row in rows] == ["sebi:106309", "sebi:106310"]
    row = rows[0]
    assert row.category == "legal/circulars" and row.published_at_precision == "date"
    # end of 16 Dec IST: a date says nothing about the hour, so the last moment is assumed
    assert row.published_at == datetime(2026, 12, 16, 18, 29, 59)  # noqa: DTZ001 (naive UTC)


def test_recovery_notices_are_stored_but_not_read(tmp_path: Path) -> None:
    with ann.NewsStore(tmp_path / "s.duckdb") as store:
        store.add(feeds.parse_sebi(SEBI, ingested()))
        got = store.unread([feeds.MARKET], NOW.date() - timedelta(days=7), "v", 10)
    assert [g["source_id"] for g in got] == ["sebi:106309"]


def test_a_date_only_stamp_never_runs_ahead_of_our_own_clock() -> None:
    same_day = datetime(2026, 12, 16, 9, 0, tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
    rows = feeds.parse_sebi(SEBI, same_day)
    # first seen mid-day: only that much is known
    assert {row.published_at for row in rows} == {same_day}


@pytest.mark.parametrize(
    "body",
    [
        b"<html>blocked</html>",
        b"",
        b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss/>",
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss/>',
        "<rss/>".encode("utf-16"),
        b"<rss><item>",
    ],
)
def test_a_document_that_is_not_the_feed_is_refused(body: bytes) -> None:
    with pytest.raises(ann.AnnouncementError):
        feeds.parse_rbi(body, ingested())
    with pytest.raises(ann.AnnouncementError):
        feeds.parse_sebi(body, ingested())


def test_a_future_item_is_dropped() -> None:
    early = NOW - timedelta(days=3)
    assert feeds.parse_rbi(RBI, early.astimezone(UTC).replace(tzinfo=None)) == []


def test_fetch_stores_the_raw_answer_and_reports_dropped_rows(tmp_path: Path) -> None:
    urls: list[str] = []

    def get(url: str) -> bytes:
        urls.append(url)
        return RBI

    rows, dropped = feeds.fetch("rbi_press_releases", get, now=lambda: NOW, keep=tmp_path)
    assert len(rows) == 1 and dropped == 1
    assert urls == [feeds.FEEDS["rbi_press_releases"].url]
    assert len(list(tmp_path.glob("*.xml"))) == 1


def test_a_refusal_is_a_stop(tmp_path: Path) -> None:
    def refuse(url: str) -> bytes:
        raise urllib.error.HTTPError(url, 429, "slow down", None, None)  # type: ignore[arg-type]

    with pytest.raises(feeds.FeedBlockedError):
        feeds.fetch("sebi_rss", refuse, now=lambda: NOW, keep=tmp_path)


def test_the_default_client_refuses_plain_http_and_redirects_to_other_hosts() -> None:
    with pytest.raises(ValueError, match="https"):
        feeds.download("http://www.rbi.org.in/x.xml")
    with pytest.raises(ValueError, match="host"):
        feeds.download("https://example.com/x.xml")


def test_rows_are_inserted_once_beside_nse_filings(tmp_path: Path) -> None:
    rows = feeds.parse_rbi(RBI, ingested())
    with ann.NewsStore(tmp_path / "s.duckdb") as store:
        assert store.add(rows) == 1
        assert store.add(rows) == 0
        got = store.unread([feeds.MARKET], NOW.date() - timedelta(days=7), "v", 10)
    assert [g["source_id"] for g in got] == ["rbi:64206"]


def test_a_stated_zone_is_honoured_and_an_unstated_one_is_ist() -> None:
    gmt = RBI.replace(b"17:40:00</pubDate>", b"17:40:00 GMT</pubDate>")
    [row] = feeds.parse_rbi(gmt, ingested())
    assert row.published_at == datetime(2026, 12, 16, 17, 40)  # noqa: DTZ001 (naive UTC)


def test_ids_are_namespaced_by_source() -> None:
    rbi = feeds.parse_rbi(RBI, ingested())[0]
    sebi = feeds.parse_sebi(SEBI.replace(b"_106309", b"_64206"), ingested())[0]
    assert rbi.source_id != sebi.source_id


def test_a_byte_order_mark_is_accepted() -> None:
    assert len(feeds.parse_rbi(b"\xef\xbb\xbf" + RBI, ingested())) == 1


def test_a_feed_where_every_item_is_unreadable_is_an_error(tmp_path: Path) -> None:
    broken = SEBI.replace(b"16 Dec, 2026", b"yesterday")
    with pytest.raises(ann.AnnouncementError, match="unreadable"):
        feeds.fetch("sebi_rss", lambda _: broken, now=lambda: NOW, keep=tmp_path)


def test_a_block_page_served_as_200_is_a_stop(tmp_path: Path) -> None:
    page = b"<html><body>Please verify you are human</body></html>"
    with pytest.raises(feeds.FeedBlockedError):
        feeds.fetch("rbi_press_releases", lambda _: page, now=lambda: NOW, keep=tmp_path)


def test_escaped_markup_is_removed_not_passed_on() -> None:
    assert feeds._text("a &lt;script&gt;alert(1)&lt;/script&gt; b &amp; c") == "a alert(1) b & c"


def test_a_download_that_drips_past_the_total_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Slow:
        def __enter__(self) -> "Slow":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read1(self, size: int) -> bytes:
            assert size <= 16384  # asked for a few KB at most, so the clock is checked often
            return b"x"

    ticks = iter([0.0, 0.0, 100.0, 200.0])
    monkeypatch.setattr(feeds, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(feeds._OPENER, "open", lambda *a, **k: Slow())
    with pytest.raises(ann.AnnouncementError, match="not finished"):
        feeds.download(feeds.FEEDS["sebi_rss"].url)
