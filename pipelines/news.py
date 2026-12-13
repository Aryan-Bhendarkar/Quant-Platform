"""The daily run's news step (P0-17).

It never fails the run: each part (collect, read, research) records its own trouble and the run
goes on without news (ADR 0018). The one thing it remembers is an NSE refusal, so the next
scheduled run does not send the same request again (ADR 0017 clause 6).
"""

import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final

from qp.data import announcements, nse_web
from qp.data.calendar import IST
from qp.llm import news
from qp.llm.claude import Runner

log = logging.getLogger("qp.daily")

BLOCK_FLAG: Final = "nse_blocked.txt"  # the owner deletes it once NSE answers by hand again
BATCH: Final = 100
MAX_BATCHES: Final = 2


def news_step(
    data_dir: Path,
    *,
    previous_session: Callable[[date], date],
    latest: Callable[[], date],
    symbols: Callable[[date], Sequence[str]],
    transport: Callable[[], Any] = nse_web.nse_transport,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
    runner: Runner | None = None,
) -> Callable[[date], None]:
    flag = data_dir / BLOCK_FLAG

    def collect(store: announcements.NewsStore, session: date) -> str:
        if flag.exists():
            return f"not asked: NSE refused us earlier (delete {flag.name} to retry)"
        # start a session early so filings made after the last run are picked up; the newest
        # session also takes everything up to today
        start = previous_session(session)
        end = now().date() if session == latest() else session
        try:
            rows = announcements.fetch(transport(), start, end, now=now())
        except nse_web.NseBlockedError as error:
            flag.write_text(f"{now().isoformat()} {error}\n", encoding="utf-8")
            raise
        return f"{store.add(rows)} new of {len(rows)} filings {start}..{end}"

    def read(store: announcements.NewsStore, session: date) -> str:
        wanted = list(symbols(session))
        done = calls = 0
        for _ in range(MAX_BATCHES):
            batch = store.unread(wanted, previous_session(session), news.READ_VERSION, BATCH)
            if not batch:
                break
            features, reply = news.read_filings(batch, runner=runner)
            store.add_features(
                features, prompt_version=news.READ_VERSION, model_id=reply.model_id, now=now()
            )
            done, calls = done + len(features), calls + 1
            if len(features) < len(batch):
                break  # asking again for what it skipped would spend the plan twice
        left = len(store.unread(wanted, previous_session(session), news.READ_VERSION, 10_000))
        return f"read {done} in {calls} call(s), {left} unread"

    def research(store: announcements.NewsStore, session: date) -> str:
        if session != latest():
            return "skipped: only the newest session is researched"
        if store.has_research(session, news.RESEARCH_VERSION):
            return "already stored"
        body, reply = news.research_market(session.isoformat(), runner=runner)
        store.add_research(
            session, body, prompt_version=news.RESEARCH_VERSION, model_id=reply.model_id, now=now()
        )
        return f"{len(body['points'])} points"

    def step(session: date) -> None:
        with announcements.NewsStore(data_dir / "state.duckdb") as store:
            for name, part in (("collect", collect), ("read", read), ("research", research)):
                try:
                    status, detail = "ok", part(store, session)
                except Exception as error:  # news must never fail the run
                    status, detail = "failed", f"{type(error).__name__}: {error}"[:500]
                    log.warning("news %s failed for %s: %s", name, session, detail)
                log.info("news %s %s: %s", name, session, detail)
                store.record_run(session, status, f"{name}: {detail}", now())

    return step
