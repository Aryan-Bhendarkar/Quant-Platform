# Handoff: where the build stands and what comes next

Read this first in every new Claude Code session, then `CLAUDE.md`. Update the "Status" and
"Last session" sections at the end of every session (`/continue` does this).

## Status (2026-12-11)

- PRs #6 (P0-04) and #7 (P0-14) merged. Open: **P0-12** PR (`ticket/P0-12-third-party-history`).
- Done: P0-01, P0-02, P0-04, P0-09, P0-14. In review: P0-12.
- `prices_daily` now holds 2005-01-03 to 2026-12-10 (8.74 M rows, 252 MB) with a `source`
  column: `nse_manual` (official files), `nsedata4me` (2005-2009), `tejhq` (2010 on). Two
  official days match exactly; TejHQ and NSEDATA4ME agree on every shared row
  (`docs/research/p0-12-history-import-2026-12-11.md`). Not yet verified for research: P0-13.
- Daily run: `market_data` (stored day, else inbox bhavcopy, else SmartAPI with the anchor check)
  and `nse_check`. SmartAPI evening candles for 2026-12-09/10 equal the official rows exactly.
- History decision: **ADR 0014**. NSE MCP servers are configured in `.mcp.json`.

## Next tickets, in order

1. **P0-10** inbox importer and `qp data todo` (no owner input needed to build). The 222 files
   already in `A:\qp-data\raw\` are filed; the importer must accept that layout.
2. **P0-12** in review (history imported).
3. **P0-11** security master.
4. **P0-13** verification. Needs the owner's ~60 downloads: generate the list, then stop and ask.
5. **P0-15** liquidity universe and SURVIVOR_ONLY stamp; then P0-05, P0-06 (reduced), P0-08.
6. **P0-03** cost model: protected, owner mode only.
7. P1 tickets in index order; **P1-11** (risk-flag data) before P1-08.
8. Check after the first evening runs: compare SmartAPI rows stored on the evening of their
   session with NSE MCP (closes final at 18:00 IST? ADR 0013), and read `checks/nse_mcp/`.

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

- Review and merge the P0-12 PR.
- P0-03: restart Claude Code with `$env:QP_OWNER_MODE=1; claude`. The contract notes
  `CMTR71775.pdf`, `CMTR72260.pdf`, `CMTR72349.pdf` are already in `A:\qp-data\`.
- Proposal `docs/proposals/2026-12-11-holdout-capped-price-loader.md` (protected zone).
- Optional: protect `checks/nse_mcp/accepted.json` in the protect hook.
- Optional: delete `A:\qp-data\inbox\third_party\` (first manual copy; the pinned copy is in
  `raw/third_party/`) and `A:\qp-data\backup\prices_daily-before-P0-12` once P0-12 is merged.
- Decide: TejHQ updates daily from the official bhavcopy. Using it as the primary daily source
  (SmartAPI as fallback) would end the SmartAPI rate-limit failures; needs an ADR.
- Optional: India VIX before 2010-07-19, if NSE offers it.

## Last session

- 2026-12-11 (Claude Code): merged #6 and #7. P0-12 built: `qp data history download` (pinned,
  hashed) and `qp data history import`; real run imported 8.74 M rows in 31 s. Quant review found
  that official files could no longer be imported over third-party days; fixed (an official file
  replaces a matching third-party day, refuses a differing one). 199 tests pass, 22 leakage.
  The run of 2026-12-11 10:09 failed loudly for session 2026-12-10 (SmartAPI 403s, 123 of 250);
  TejHQ now holds that session. Owner mode was not on, so P0-03 waits.

- 2026-12-10 (Claude Code, continued): the scheduled runs of 2026-12-09 19:57 and 2026-12-10
  11:22 never finished. A manual run took 51 minutes: SmartAPI answered many candle requests
  with 403 "exceeding access rate", each retried for up to 50 s, past the 30-minute timeout.
  Fixed on P0-04 (15-minute request budget, ETFs and most traded first, shorter retries, stop
  after 10 failures in a row); the session 2026-12-09 is now stored (coverage 235 of 252). The
  anchor check refused PRIVISCL and PVRINOX: SmartAPI's 2026-12-07 closes differ from the
  official bhavcopy by 0.1–0.2% with no corporate action. P0-14 got two more review rounds
  (catch-up lock-up, sampling, lag detection); 175 tests pass, 20 leakage-marked.
  - Watch: tonight's run should finish within 30 minutes; read `logs/` and `checks/nse_mcp/`.

- 2026-12-09 (evening, Claude Code `/continue 2`): P0-04 and P0-14 to review.
  - P0-04: verified stored bars against NSE MCP (NIFTYBEES 5 sessions, exact) and SmartAPI's
    adjusted 2005 prices against NSE corporate actions (5 exact). Two quant-review rounds found
    that split-adjusted or not-yet-final SmartAPI candles could be stored as traded; fixed with an
    anchor check, an 18:00 IST deferral and refusal of restated rows. PR #6, CI green.
  - P0-14: NSE MCP client (stateless JSON-RPC, verified live), nightly `nse_check`. Quant review
    found the first version failed open; fixed (sticky suspect, EQ re-checks, incomplete status,
    3-in-a-row rule). Real-data check: RELIANCE 1339.0, TCS 2664.6, NIFTYBEES 295.1 (EQ).
  - Tests: `check.ps1` green, 165 passed; 17 leakage-marked tests pass.
  - Surprises: NSE corporate-action files miss early events (WIPRO, ITC 2005) and hold no ETF
    actions; NSE MCP bulk quotes carry no series; SmartAPI's v1 host refuses candles (v2 works).


- 2026-12-09 (later): owner downloaded 217 reference and index files; checked and filed into
  `A:\qp-data\raw\` with `raw/manifest_manual.csv`. See `docs/research/manual-downloads-check-2026-12-09.md`.

- 2026-12-09: planning session (not Claude Code). Added ADR 0014, research notes, tickets
  P0-10…P0-15 and P1-11, `.mcp.json`, this handoff and `/continue`.
