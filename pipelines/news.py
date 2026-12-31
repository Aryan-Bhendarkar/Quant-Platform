"""The daily run's news work (P0-17): once per run, after the sessions are processed.

It never fails the run. It returns a short note when something went wrong, which the run adds to
its result. Filings are fetched from where the last good collection ended, so a failed or blocked
day is picked up later, and unread filings stay in the queue for `BACKLOG_DAYS`. Filings are read
one company per call, newest first, at most `MAX_READ_CALLS_PER_DAY` calls in an IST day over all
runs; the research note is one more call. Those share one time budget. The morning advisor
(`pipelines.advisor`) has its own, and counts as one of the capped calls. An NSE refusal is
remembered so it is not sent again (ADR 0017 clause 6).
"""

import logging
import time
import urllib.error
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final

from pipelines import advisor, advisor_score
from qp.data import announcements, nse_web, price_bands, regulator_feeds
from qp.data.calendar import IST
from qp.llm import claude, news
from qp.validation.guard import require_operational

log = logging.getLogger("qp.daily")

BLOCK_FLAG: Final = (
    nse_web.BLOCK_FLAG
)  # one flag for every NSE caller; `qp data nse-clear` clears it
FEED_BLOCK: Final = "{name}_blocked.txt"  # the same, per regulator feed
PER_CALL: Final = 100  # filings of one company in one call; any more wait for the next run
MAX_READ_CALLS_PER_DAY: Final = 80  # busiest day seen had 72 companies; the rest waits
MAX_FAILED_CALLS: Final = 2  # in a row: a plan limit fails every call, so stop asking
RESEARCH_SECONDS: Final = 90  # kept back from reading while the note is missing (seen: 14-32 s)
LOOKBACK_DAYS: Final = 14  # furthest a collection reaches back after an outage
FIRST_LOOKBACK_DAYS: Final = 3
BACKLOG_DAYS: Final = 7
EXPIRY_DAYS: Final = 2  # warn about unread filings that leave the queue within this many days
BUDGET_SECONDS: Final = 480  # the whole news work; the daily run is killed at 30 minutes
LATEST_ADVICE_SECONDS: Final = 20 * 60  # into the run; later than this the opinion is skipped
MIN_CALL_SECONDS: Final = 30
STALE_AFTER: Final = timedelta(hours=6)  # a run with nothing pending collects only if older


def news_job(  # noqa: PLR0915 (three small closures share one data folder and budget)
    data_dir: Path,
    *,
    symbols: Callable[[date], Sequence[str]],
    latest: Callable[[], date],
    transport: Callable[[], Any] = nse_web.nse_transport,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
    runner: claude.Runner | None = None,
    feed_get: Callable[[str], bytes] = regulator_feeds.download,
    clock: Callable[[], float] = time.monotonic,
    advise: bool = False,
    run_age: Callable[[], float] | None = None,
    previous_session: Callable[[date], date] | None = None,
) -> Callable[..., str]:
    if advise:  # advising also scores the picks on recent prices (CLAUDE.md rule 5)
        require_operational("news_job")
    built = time.monotonic()  # the job is built as the daily run starts
    age = run_age or (lambda: time.monotonic() - built)

    def ask_nse(request: Callable[[], Any]) -> Any:
        """One NSE website request: never after a refusal, and a new refusal is remembered."""
        if reason := nse_web.block_reason(data_dir, now()):
            raise announcements.AnnouncementError(
                f"not asked: {reason} (`qp data nse-clear` to retry)"
            )
        try:
            return request()
        except nse_web.NseBlockedError as error:
            if warning := nse_web.remember_refusal(data_dir, error, now()):
                raise nse_web.NseBlockedError(f"{warning} Refusal: {error}") from error
            raise

    def band_list(_: announcements.NewsStore, deadline: float) -> str:
        """The last two sessions' band lists: a held file costs no request, and a day the laptop
        was off is picked up. Today's list may simply not be published yet."""
        assert previous_session is not None
        session, got = latest(), []
        for day in (previous_session(session), session):
            if left(deadline) < MIN_CALL_SECONDS:
                raise announcements.AnnouncementError("no time left in the news budget")
            try:
                path = ask_nse(partial(price_bands.fetch, transport(), data_dir, day))
            except urllib.error.HTTPError as error:
                if error.code != HTTPStatus.NOT_FOUND or day != now().date():
                    raise
                got.append(f"{day} not published yet")
                continue
            got.append(f"{len(price_bands.read(path))} price bands of {day}")
        return ", ".join(got)

    def collect(store: announcements.NewsStore, _: float) -> str:
        end = now().date()
        through = store.collected_through()
        # start a day early: filings can be made after the last collection
        start = (
            end - timedelta(days=FIRST_LOOKBACK_DAYS)
            if through is None
            else max(through - timedelta(days=1), end - timedelta(days=LOOKBACK_DAYS))
        )
        rows = ask_nse(
            lambda: announcements.fetch(
                transport(), start, end, now=now, keep=data_dir / "raw" / "nse" / "announcements"
            )
        )
        added = store.add(rows)
        store.mark_collected(end, now())
        return f"{added} new of {len(rows)} filings {start}..{end}"

    def feed(name: str) -> Callable[[announcements.NewsStore, float], str]:
        stop = data_dir / FEED_BLOCK.format(name=name)

        def part(store: announcements.NewsStore, deadline: float) -> str:
            if left(deadline) < MIN_CALL_SECONDS:
                raise announcements.AnnouncementError("no time left in the news budget")
            if stop.exists():
                raise announcements.AnnouncementError(
                    f"not asked: {name} refused us earlier (delete {stop.name} to retry)"
                )
            folder = data_dir / "raw" / "feeds" / name
            if any(folder.glob(f"{now():%Y%m%d}T*.xml")):
                return "already fetched today"  # reruns and catch-up do not ask again
            try:
                rows, dropped = regulator_feeds.fetch(name, feed_get, now=now, keep=folder)
            except regulator_feeds.FeedBlockedError as error:
                stop.write_text(f"{now().isoformat()} {error}\n", encoding="utf-8")
                raise
            return f"{store.add(rows)} new of {len(rows)} items, {dropped} dropped"

        return part

    def left(deadline: float) -> int:
        return int(min(claude.TIMEOUT_SECONDS, deadline - clock()))

    def read(store: announcements.NewsStore, deadline: float) -> str:
        wanted = [*symbols(latest()), regulator_feeds.MARKET]
        since = now().date() - timedelta(days=BACKLOG_DAYS)
        if not store.has_research(latest(), news.RESEARCH_VERSION):
            deadline -= RESEARCH_SECONDS
        companies: dict[str, list[dict[str, str]]] = {}
        for filing in store.unread(wanted, since, news.READ_VERSION, 10_000):  # newest first
            companies.setdefault(filing["symbol"], []).append(filing)
        allowed = MAX_READ_CALLS_PER_DAY - store.read_calls_on(now().date())
        if advise and not store.has_research(now().date(), advisor.VERSION):
            allowed -= 1  # the morning opinion has one call kept for it
        done = calls = failed = in_a_row = 0
        last_error = ""
        for symbol, filings in companies.items():
            spent = calls >= allowed or left(deadline) < MIN_CALL_SECONDS
            if spent or in_a_row >= MAX_FAILED_CALLS:
                break
            batch = filings[:PER_CALL]
            store.record_read_call(symbol, now())
            calls += 1
            try:
                features, reply = news.read_filings(batch, runner=runner, timeout=left(deadline))
            except claude.ClaudeError as error:  # one company's failure must not block the rest
                failed, in_a_row, last_error = failed + 1, in_a_row + 1, str(error)
                continue
            in_a_row = 0
            store.add_features(
                batch, features, prompt_version=news.READ_VERSION,
                model_id=reply.model_id, now=now(),
            )  # fmt: skip
            done += len(features)  # what it skipped is not asked again in this run
        waiting = len(store.unread(wanted, since, news.READ_VERSION, 10_000))
        summary = f"read {done} in {calls} call(s), {waiting} unread"
        if failed:
            raise claude.ClaudeError(f"{failed} call(s) failed, {summary}; last: {last_error}")
        return summary

    def expiring(store: announcements.NewsStore) -> int:
        """Unread filings old enough to leave the queue within `EXPIRY_DAYS`."""
        wanted = [*symbols(latest()), regulator_feeds.MARKET]
        since = now().date() - timedelta(days=BACKLOG_DAYS)
        unread = [
            len(store.unread(wanted, day, news.READ_VERSION, 10_000))
            for day in (since, since + timedelta(days=EXPIRY_DAYS))
        ]
        return unread[0] - unread[1]

    def research(store: announcements.NewsStore, deadline: float) -> str:
        session = latest()
        if store.has_research(session, news.RESEARCH_VERSION):
            return "already stored"
        if left(deadline) < MIN_CALL_SECONDS:
            raise claude.ClaudeError("no time left in the news budget")
        body, reply = news.research_market(
            session.isoformat(), runner=runner, timeout=left(deadline)
        )
        store.add_research(
            session, body, prompt_version=news.RESEARCH_VERSION, model_id=reply.model_id, now=now()
        )
        return f"{len(body['points'])} points"

    def opinion(store: announcements.NewsStore, _: float) -> str:
        return advisor.advise(
            store, data_dir, symbols(latest()), now=now(), cap=MAX_READ_CALLS_PER_DAY,
            too_late=age() > LATEST_ADVICE_SECONDS, runner=runner,
        )  # fmt: skip

    def scoring(_: announcements.NewsStore, __: float) -> str:
        return advisor_score.run(data_dir)

    def job(*, only_if_stale: bool = False) -> str:
        deadline = clock() + BUDGET_SECONDS
        troubles: list[str] = []
        try:
            with announcements.NewsStore(data_dir / "state.duckdb") as store:
                last = store.last_attempt_at()
                if (
                    only_if_stale
                    and last is not None
                    and now() - last.replace(tzinfo=UTC) < STALE_AFTER
                ):
                    return ""
                steps = (
                    ("collect", collect),
                    *((("bands", band_list),) if previous_session else ()),
                    *((name, feed(name)) for name in regulator_feeds.FEEDS),
                    ("read", read),
                    ("research", research),
                    *((("advisor", opinion), ("advisor_score", scoring)) if advise else ()),
                )
                for name, part in steps:
                    try:
                        status, detail = "ok", part(store, deadline)
                    except Exception as error:  # news must never fail the run
                        status, detail = "failed", f"{type(error).__name__}: {error}"[:300]
                        troubles.append(f"{name} failed ({detail})")
                        log.warning("news %s failed: %s", name, detail)
                    log.info("news %s: %s", name, detail)
                    store.record_run(latest(), status, f"{name}: {detail}", now())
                if count := expiring(store):
                    troubles.append(
                        f"{count} unread filing(s) drop out of the {BACKLOG_DAYS}-day queue "
                        f"within {EXPIRY_DAYS} days"
                    )
                    log.warning("news: %s", troubles[-1])
        except Exception as error:
            log.warning("news store failed: %s", error)
            troubles.append(f"news store failed ({type(error).__name__}: {error})"[:300])
        return "; ".join(troubles)

    return job
