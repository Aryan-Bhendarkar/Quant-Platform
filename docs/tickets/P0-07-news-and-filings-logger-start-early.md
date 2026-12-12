# P0-07: News and filings logger (start early)

- Phase: 0
- Status: todo
- Depends on: P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §10
- **Blocked on:** ADR 0016 (source decision, status proposed). The announcements page on nseindia.com cannot be automated (CLAUDE.md); do not write a fetcher until the owner accepts the ADR. See also docs/proposals/2026-12-12-news-data-and-holdout.md.

## Goal

Start collecting point-in-time news data now; it becomes the Phase 4 dataset.

## Acceptance criteria

- [ ] Fetch exchange announcements/filings and results for Nifty 200 daily; store raw text with `received_at`
- [ ] `qp.llm.news_job` calls `claude -p` once per day with a versioned prompt and JSON schema; validates output with Pydantic
- [ ] Stores `news_features` with `prompt_version`; failures are logged and retried next day, never block other jobs
- [ ] Runs as a step of `qp run daily`; after a missed day it fetches the gap and stores the real `received_at`, never a back-dated one
- [ ] Uses well under the Pro plan's limits (one batched call per day)

## Real-data check

- [ ] Seven consecutive days of features stored with no missing day.
