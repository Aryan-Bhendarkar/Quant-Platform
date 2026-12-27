# P0-07: News and filings logger (start early)

- Phase: 0
- Status: in review (partial; built under P0-17, ADR 0018)
- Depends on: P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §10
- **Blocked on:** ADR 0016 (source decision, status proposed). The announcements page on nseindia.com cannot be automated (CLAUDE.md); do not write a fetcher until the owner accepts the ADR. See also docs/proposals/2026-12-12-news-data-and-holdout.md.

## Goal

Start collecting point-in-time news data now; it becomes the Phase 4 dataset.

## Acceptance criteria

- [x] Fetch exchange announcements/filings and results for Nifty 200 daily; store raw text with `received_at`
- [ ] `qp.llm.news_job` calls `claude -p` once per day with a versioned prompt and JSON schema; validates output with Pydantic
- [x] Stores `news_features` with `prompt_version`; failures are logged and retried next day, never block other jobs
- [x] Runs as a step of `qp run daily`; after a missed day it fetches the gap and stores the real `received_at`, never a back-dated one
- [ ] Uses well under the Pro plan's limits (one batched call per day)

## Real-data check

- [x] Seven consecutive days of features stored with no missing day.

## Evidence (2026-12-27, from the nightly run's `state.duckdb` and tests)

- Fetch: 5,008 rows from 2026-12-17 to 27, none with empty text (median 150 characters). This is
  NSE's announcement text, all symbols; results arrive as filings. **Attached PDFs are not read.**
  The time column is `ingested_at` (the ticket's `received_at`).
- Store and retry: 851 `news_features` rows with `prompt_version`; a failed call leaves filings
  queued and the run successful (`tests/test_news.py`).
- Daily run and gaps: news runs inside `qp run daily` (not a registry step); a missed day is fetched
  by the next good run with its real time (`test_a_missed_day_is_collected_by_the_next_good_run`).
- Seven days: features stored on every day 2026-12-20 to 27 (8 days). These are `v1` labels, read in
  mixed batches.
- Not ticked: "once per day" is no longer true (one call per company, at most 80 a day, ADR 0018
  amendment), and plan usage has never been measured.
- The "Blocked on ADR 0016" line above is out of date: ADR 0018 superseded its source decision.
