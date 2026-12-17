# P0-17: Automated news collection and Claude research

- Phase: 0 (collection), features stay shadow until Phase 4
- Status: review
- Depends on: P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §8, §10, §18; ADR 0017, ADR 0018

## Goal

`qp run daily` collects filings and news and has Claude turn them into stored features, with no
manual step.

## Acceptance criteria

- [x] NSE announcements collected per pending day through `qp.data.nse_web`; date range and row
      limit measured, and a truncated answer refused
- [x] At least one free news source with terms read and recorded, chosen after a real request
      (RBI press releases and the SEBI feed, 2026-12-17; see Evidence)
- [x] `raw_announcements` and `news_features` as in ADR 0016, insert-only, with `published_at` and
      `ingested_at` kept apart; leakage test
- [x] `src/qp/llm/` calls `claude -p` with a JSON schema and no tools; test that it imports nothing
      from `qp.execution`; the API key variable is removed from its environment
- [x] Prompt-injection test: instructions inside a filing change no tool use and no schema
- [x] Research call with web search only; output stored with its sources
- [x] A failed source, failed call or plan limit leaves the daily run successful and flagged
- [x] A refused NSE request is remembered and not re-sent by the next scheduled run
- [x] `scripts\windows\check.ps1` passes

## Before features may change an order

- [ ] Read filings one company per call: today text in one filing can colour the labels of others
      in the same batch
- [ ] A `research_as_of` accessor that filters on `computed_at`

## Real-data check

- [ ] Five consecutive sessions collected; rows, calls, duration and plan usage reported

## Evidence (2026-12-13)

- One real run for 2026-12-11, into a scratch data folder: 932 filings stored (585 symbols), 140
  read in 2 calls, 8 research points, 147 s. No truncation seen up to 932 rows.
- The news step alone is over the 2-minute target for the daily run; it is capped at 8 minutes.
- Labels are not stable: the same filings gave 4 red flags on one run and 2 on the next. Treat
  them as noisy until measured.
- The market note cites web pages nobody has checked. It is context, not a fact source.
- Open: no general news API yet (GDELT refused with HTTP 429); five-session check not done.

## Evidence: regulator feeds (2026-12-17)

- **RBI press releases** (`rbi.org.in/pressreleases_rss.xml`): HTTP 200 to an honest user agent,
  10 items, full text, a time to the second (IST). RBI's copyright policy allows accurate
  reproduction with RBI named as the source. Its robots.txt returns a block page, not a policy.
- **SEBI** (`sebi.gov.in/sebirss.xml`): HTTP 200, 30 items, robots.txt allows all paths. Dates only,
  no time: an item is claimed public from the end of that IST day, or from when we first saw it
  if earlier. 3 of 30 items were appeal PDFs with no item id and were dropped.
- One live fetch through the real code into a scratch store: 37 rows, 0 refused. SEBI categories
  seen: recovery proceedings 13 (stored, not read), orders 11, circulars 3.
- Each feed is fetched once per run, has its own refusal flag (`<feed>_blocked.txt`), and a
  failure leaves the run successful and flagged. Items are stored under symbol `MARKET` and read
  with the existing filings prompt (no version change); reading them with a market-wide prompt is
  a later decision once their labels have been looked at.

## Review fixes (2026-12-17)

- News now runs **after** the sessions, so a slow source or Claude call cannot delay prices. It is
  skipped when a session is deferred (the next run does it), and a run with nothing pending
  collects only if the last attempt is over 6 hours old.
- A few odd NSE rows are dropped and logged instead of refusing the whole answer (which stalled
  collection until the 14-day look-back lost days). No good rows, more bad than good, or more
  than 3 (or 1 in 20) still refuses it.
- Feed downloads are capped at 60 s in total and read in small chunks; feed text is
  stripped, decoded and stripped again.
- Remaining: the five-session check, per-company reading and `research_as_of` (see above), and
  the feeds' short windows (RBI about 10 items, SEBI about 30): a gap of several days can lose items.

