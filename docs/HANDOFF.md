# Handoff: where the build stands and what comes next

Read this first in every new Claude Code session, then `CLAUDE.md`. Update the "Status" and
"Last session" sections at the end of every session (`/continue` does this).

## Status (2026-12-09)

- Branch: `ticket/P0-04-price-ingestion` (not pushed).
- Done: P0-01, P0-02, P0-09. In progress: P0-04 (bhavcopy parser for old and UDiFF layouts,
  SmartAPI daily fallback and backfill, ADRs 0012–0013, price-history brief).
- New decision: **ADR 0014**. History comes from verified third-party copies of NSE bhavcopy
  (TejHQ from 2010, NSEDATA4ME snapshot for 2005–2009), checked against official files and NSE's
  MCP server. Survivor-only data can never pass a gate.
- New research notes: `docs/research/nse-mcp-evaluation.md`,
  `docs/research/nse-website-features.md`.
- NSE MCP servers are configured for Claude Code in `.mcp.json` (approve them on first use).

## Next tickets, in order

1. **Finish P0-04**: close it with the SmartAPI recent-bars path and the parser; its "real-data
   check" for history moves to P0-13. Commit, tick criteria, set status `review`.
2. **P0-14** NSE MCP client (no owner input needed).
3. **P0-10** inbox importer and `qp data todo` (no owner input needed to build).
4. **P0-12** third-party history import (data only; no third-party code).
5. **P0-11** security master.
6. **P0-13** verification. Needs the owner's ~60 downloads: generate the list, then stop and ask.
7. **P0-15** liquidity universe and SURVIVOR_ONLY stamp; then P0-05, P0-06 (reduced), P0-08.
8. **P0-03** cost model: protected, owner mode only.
9. P1 tickets in index order; **P1-11** (risk-flag data) before P1-08.

## Owner-only tasks (Claude cannot do these)

- Manual downloads in `docs/owner-downloads.md` (sections A, B now; C after P0-13).
- The two emails in `docs/owner-downloads.md` section D.
- Owner-mode tickets (`protected: owner-mode`): start Claude Code with
  `$env:QP_OWNER_MODE=1; claude` and review every line.
- Secrets in `.env`, git identity, pushing to GitHub, merging PRs.

## Rules for autonomous sessions

- One ticket per branch, test first for money/risk/validation/execution/data-quality code,
  `scripts\windows\check.ps1` must pass, quant-reviewer agent before PRs touching data or signals.
- Never automate downloads from nseindia.com or niftyindices.com, by script or browser agent.
- NSE MCP: ≤ 1 call per second, cache results, keep only `EQ`/ETF series, never call `force_gc`.
- Third-party datasets: data only. Do not copy, vendor or run their code (NSEDATA4ME is GPL).
- Stop and write in "Blocked" below when a step needs the owner.

## Blocked (waiting for the owner)

- Optional: India VIX before 2010-07-19, if NSE offers it.

## Last session

- 2026-12-09 (later): owner downloaded 217 reference and index files; checked and filed into
  `A:\qp-data\raw\` with `raw/manifest_manual.csv`. See `docs/research/manual-downloads-check-2026-12-09.md`.

- 2026-12-09: planning session (not Claude Code). Added ADR 0014, research notes, tickets
  P0-10…P0-15 and P1-11, `.mcp.json`, this handoff and `/continue`.
