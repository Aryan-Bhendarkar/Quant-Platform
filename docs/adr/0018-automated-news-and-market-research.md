# ADR 0018: News and market research are automated, and Claude reads them

- Status: accepted
- Date: 2026-12-13
- Decided by: the owner
- Supersedes: ADR 0016's source decision (hand-dropped files). Its stored schema,
  `received_at` rules and batching limits still apply.
- Related: ADR 0017 (NSE access), spec sections 8, 10 and 18.

## Context

News and market research are core to the platform and must run with no manual step. The owner has
a Claude Pro plan, and the spec already plans a daily `claude -p` batch. ADR 0016 made a manual
file drop the source because automated NSE requests were then forbidden; ADR 0017 changed that.

Checked 2026-12-13, one request each:

| Source | Result |
| --- | --- |
| NSE corporate announcements (`/api/corporate-announcements`) | answers; 20 rows with time, ISIN, text and attachment. Date range and row limit not yet tested |
| GDELT document API | HTTP 429 on the first request; not usable until it answers reliably |

## Decision

1. **Exchange filings** come from the NSE announcements feed through `qp.data.nse_web`, inside the
   daily run. This is the primary, timestamped source.
2. **General news** comes from free news APIs or publisher feeds whose terms allow automated
   personal use. Each is added only after its terms are read and one real request succeeds. A
   source that refuses or rate-limits is skipped, never worked around.
3. **Claude does the reading and the market research** with `claude -p` on the Pro plan: one batch
   for filings and news, and one research call that may search the web.
4. **Safety.** Fetched text is untrusted. The reading call runs with no tools and a fixed JSON
   schema. The research call gets web search only. Neither can write files, run commands or reach
   anything in `qp.execution`. News may cancel or shrink an order, never add one.
5. **No API billing by accident.** `ANTHROPIC_API_KEY` is removed from the job's environment, and
   `--bare` is not used, because it authenticates only with an API key.
6. **Failure is normal.** If a source or Claude fails, or the plan limit is reached, the daily run
   finishes without news features and says so.

## Consequences

- Every news row is inside the price holdout (from 2025-01-01). News features can run live, in
  shadow and in paper, but cannot be backtested, so they earn a place only on forward evidence.
  The gate file does not change.
- The manual drop through the inbox stays as a backup.
- Pro plan limits are shared with the owner's own use. Calls and duration are logged, and the
  volume is measured in the first week.
- A model or prompt change creates a new feature version; old rows are kept.

## Alternatives considered

- Manual drop (ADR 0016): a skipped day is a permanent hole.
- Paid vendor feed: cost and storage terms unconfirmed; remains the upgrade path.
- Claude API: billed per use, while the plan is already paid for.
- Local FinBERT only: no reasoning about filings; kept as the fallback.

## Amendment 2026-12-27: one company per call (P0-17)

Decision 3's "one batch for filings and news" is replaced: each reading call holds the filings of
one company, so text in one company's filing cannot colour another's labels. RBI and SEBI items
share one call of their own. At most 80 reading calls an IST day over all runs (the busiest day
stored, 2026-12-18, had 72 companies with readable filings), plus the research call; what does not
fit waits for up to 7 days, newest first. A company with a filing still unread after a call for it
goes to the back of the queue, so one that always fails cannot hold up the rest. The run note says
when unread filings are within 2 days of leaving the queue. Rows read this way have prompt version
`filings-v2-sonnet-5-5`; `v1` rows were read in mixed batches and must not be used for orders. The
new version means the last 7 days of filings are read again, so the first runs use the full 80 calls.
Unmeasured: the plan usage of up to 80 small calls, and how many fit in the 8-minute budget of one
run.

## Amendment 2026-12-30: the morning advisor

Owner request. One more web-search call each weekday morning (`pipelines/advisor.py`) gives picks to
buy, avoid and watch from the liquid symbol list. Only the date and that list are sent. It counts as
one of the 80 capped calls, so reading gets 79 until it has spoken. It is opinion only: no order,
strategy or feature reads it. Scoring its picks against later prices waits for an owner-mode change
(`docs/proposals/2026-12-30-advisor-scoring.md`).
