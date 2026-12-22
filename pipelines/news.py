"""The daily run's news work (P0-17): once per run, before the sessions are processed.

It never fails the run. It returns a short note when something went wrong, which the run adds to
its result. Filings are fetched from where the last good collection ended, so a failed or blocked
day is picked up later, and unread filings stay in the queue for `BACKLOG_DAYS`. All model calls
share one time budget. An NSE refusal is remembered so it is not sent again (ADR 0017 clause 6).
"""

import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from qp.data import announcements, nse_web, regulator_feeds
from qp.data.calendar import IST
from qp.llm import claude, news

log = logging.getLogger("qp.daily")

BLOCK_FLAG: Final = (
    nse_web.BLOCK_FLAG
)  # one flag for every NSE caller; `qp data nse-clear` clears it
FEED_BLOCK: Final = "{name}_blocked.txt"  # the same, per regulator feed
BATCH: Final = 100
MAX_BATCHES: Final = 3
LOOKBACK_DAYS: Final = 14  # furthest a collection reaches back after an outage
FIRST_LOOKBACK_DAYS: Final = 3
BACKLOG_DAYS: Final = 7
BUDGET_SECONDS: Final = 480  # the whole news work; the daily run is killed at 30 minutes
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
) -> Callable[..., str]:
    def collect(store: announcements.NewsStore, _: float) -> str:
        if reason := nse_web.block_reason(data_dir, now()):
            raise announcements.AnnouncementError(
                f"not asked: {reason} (`qp data nse-clear` to retry)"
            )
        end = now().date()
        through = store.collected_through()
        # start a day early: filings can be made after the last collection
        start = (
            end - timedelta(days=FIRST_LOOKBACK_DAYS)
            if through is None
            else max(through - timedelta(days=1), end - timedelta(days=LOOKBACK_DAYS))
        )
        try:
            rows = announcements.fetch(
                transport(), start, end, now=now, keep=data_dir / "raw" / "nse" / "announcements"
            )
        except nse_web.NseBlockedError as error:
            if warning := nse_web.remember_refusal(data_dir, error, now()):
                raise nse_web.NseBlockedError(f"{warning} Refusal: {error}") from error
            raise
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
        done = calls = 0
        while calls < MAX_BATCHES and left(deadline) >= MIN_CALL_SECONDS:
            batch = store.unread(wanted, since, news.READ_VERSION, BATCH)
            if not batch:
                break
            features, reply = news.read_filings(batch, runner=runner, timeout=left(deadline))
            store.add_features(
                batch, features, prompt_version=news.READ_VERSION,
                model_id=reply.model_id, now=now(),
            )  # fmt: skip
            done, calls = done + len(features), calls + 1
            if len(features) < len(batch):
                break  # asking again at once for what it skipped would spend the plan twice
        waiting = len(store.unread(wanted, since, news.READ_VERSION, 10_000))
        return f"read {done} in {calls} call(s), {waiting} unread"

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
                    *((name, feed(name)) for name in regulator_feeds.FEEDS),
                    ("read", read),
                    ("research", research),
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
        except Exception as error:
            log.warning("news store failed: %s", error)
            troubles.append(f"news store failed ({type(error).__name__}: {error})"[:300])
        return "; ".join(troubles)

    return job
