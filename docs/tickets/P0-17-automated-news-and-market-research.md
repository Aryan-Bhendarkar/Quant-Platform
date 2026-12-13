# P0-17: Automated news collection and Claude research

- Phase: 0 (collection), features stay shadow until Phase 4
- Status: todo
- Depends on: P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §8, §10, §18; ADR 0017, ADR 0018

## Goal

`qp run daily` collects filings and news and has Claude turn them into stored features, with no
manual step.

## Acceptance criteria

- [ ] NSE announcements collected per pending day through `qp.data.nse_web`; date range and row
      limit measured, and a truncated answer refused
- [ ] At least one free news source with terms read and recorded, chosen after a real request
- [ ] `raw_announcements` and `news_features` as in ADR 0016, insert-only, with `published_at` and
      `ingested_at` kept apart; leakage test
- [ ] `src/qp/llm/` calls `claude -p` with a JSON schema and no tools; test that it imports nothing
      from `qp.execution`; the API key variable is removed from its environment
- [ ] Prompt-injection test: instructions inside a filing change no tool use and no schema
- [ ] Research call with web search only; output stored with its sources
- [ ] A failed source, failed call or plan limit leaves the daily run successful and flagged
- [ ] A refused NSE request is remembered and not re-sent by the next scheduled run
- [ ] `scripts\windows\check.ps1` passes

## Real-data check

- [ ] Five consecutive sessions collected; rows, calls, duration and plan usage reported
