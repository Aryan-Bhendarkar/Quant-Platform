# Handoff: where the build stands and what comes next

Read this first in every new Claude Code session, then `CLAUDE.md`. Update the "Status" and
"Last session" sections at the end of every session (`/continue` does this).

## Status (2026-12-12)

- PRs #6 (P0-04) and #7 (P0-14) merged. Open: **P0-12** PR (`ticket/P0-12-third-party-history`)
  and **P0-03** PR (`ticket/P0-03-cost-model`).
- Done: P0-01, P0-02, P0-04, P0-09, P0-14. In review: P0-12, P0-03 (PR #9 corrected
  2026-12-12 and ready to merge).
- `prices_daily` holds 2005-01-03 to 2026-12-10 (8.74 M rows) with a `source` column
  (`nse_manual`, `nsedata4me`, `tejhq`). P0-13 not yet verified for research.
- Data verified against NSE: NIFTYBEES 2026-12-01 to 12-07 equal NSE's MCP server exactly;
  NSE's corporate-action files explain SmartAPI's adjusted 2005 prices but miss some 2005 events
  (`docs/research/p0-04-verification-2026-12-09.md`).
- Daily run now: `market_data` (inbox bhavcopy, else SmartAPI with the anchor check) and
  `nse_check` (previous session's closes vs NSE MCP).
- History decision: **ADR 0014** (verified third-party copies of NSE bhavcopy; survivor-only data
  can never pass a gate). NSE MCP servers are configured for Claude Code in `.mcp.json`
  (approve them on first use).

## Next tickets, in order

1. **P0-10** inbox importer and `qp data todo` (no owner input needed to build). The 222 files
   already in `A:\qp-data\raw\` are filed; the importer must accept that layout.
2. **P0-12** third-party history import (data only; no third-party code). Needs the owner to
   download the TejHQ / NSEDATA4ME data files (see Blocked).
3. **P0-11** security master.
4. **P0-13** verification. Needs the owner's ~60 downloads: generate the list, then stop and ask.
5. **P0-15** liquidity universe and SURVIVOR_ONLY stamp; then P0-05, P0-06 (reduced), P0-08.
6. ~~**P0-03** cost model~~ — built and corrected; PR #9 ready to merge.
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

- Merge PR #6 (P0-04), then the P0-14 PR (retarget it to `main` first).
- Commit your edit to `.env.example` yourself (agents may not touch env files); the secrets
  hook found no values in it.
- P0-12: download the history datasets named in ADR 0014 (TejHQ `tejhq/indian-markets` raw tree
  from 2010; NSEDATA4ME snapshot 2005–2009) into `A:\qp-data\inbox\third_party\`. Data only.
- P0-03: nothing blocking the merge — the five golden fixtures were read off Angel One's
  calculator on 2026-12-12 and the model reconciles with them. Still worth doing when convenient:
  a real Angel One contract note would settle whether the ₹5 brokerage minimum really applies to
  sell legs (their calculator floors the buy leg only; we encode the published policy, both legs)
  and whether DP is ₹20 flat or ₹20 plus a separate CDSL component. Adding a contract note as a
  sixth fixture row needs no code change.
- Optional: India VIX before 2010-07-19, if NSE offers it.

## Last session

- 2026-12-12 (Claude Code, owner mode): **P0-03 cost model corrected and PR #9 made mergeable.**
  The branch had modelled Angel One delivery brokerage as ₹0 and omitted the IPFT levy and the DP
  charge, so a ₹1.5 lakh round trip came out ₹338.56 against an actual ₹409.70 — 21% light, the
  exact failure CLAUDE.md rule 3 exists to prevent. Driving Angel One's own calculator over five
  round trips pinned the real model
  (`docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`), and this session applied
  `docs/proposals/2026-12-12-cost-model-corrections.md` in full:
  - `config/costs.yaml`: brokerage is now `percent_capped` — `min(₹20, 0.1% × turnover)` floored at
    ₹5 per order, from 2019-10-01 (the `zero` and `flat_or_percent_min` blocks are gone); new
    `ipft_fee` block at 0.0001% both sides; IPFT added to the GST base; new top-level `depository`
    section with a ₹20-per-selling-ISIN DP charge. Every block now states whether it is
    calculator-verified (2026-12-12 regime) or circular-only.
  - `src/qp/validation/costs.py`: `Charges` gains an `ipft_fee` line; new
    `settlement_charges(sell_isins, on_date) -> SettlementCharges` returns the DP charge and its
    GST, kept out of `charges()` because it is per ISIN per day (ADR 0015 §5). A round trip is
    `charges(buy) + charges(sell) + settlement_charges(1)`.
  - Fixture rewritten: five observed round trips replacing the three invented ones, each with the
    per-leg breakdown and the per-row brokerage gap caused by the calculator flooring only the buy
    leg (a calculator bug — we encode Angel One's published policy). ADR 0015 corrected.
  - 228 tests pass (was 203), `check.ps1` green. Worst reconciliation residual ₹0.02 on a round
    trip, inside the ticket's ₹0.05 tolerance; the gap is the calculator's float half-paisa ties.
  - Open for the owner: a real contract note to confirm the ₹5 sell-leg floor and the DP split.

- 2026-12-11 (Claude Code, owner mode): P0-03 built. `qp.validation.costs.charges()` returns the
  seven-line breakdown rounded to paisa (ROUND_HALF_UP) against a dated rate table in
  `config/costs.yaml` (ADR 0015). `qp.validation.costs.tax()` picks the STCG/LTCG rate per trade
  by `sell_date` so the Finance Act 2024 mid-FY transition is priced correctly; LTCG exemption is
  applied highest-rate regime first. 28 new tests: 3 Angel One golden fixtures,
  Hypothesis property tests, rule checks (STT both sides, stamp duty buy-only, GST base, dated
  rate-table switch at 2024-10-01), tax tests for both regimes and a mixed FY 2024-25. Quant
  reviewer: no BLOCKERS/HIGH; MED on per-trade rate pick addressed; MED on STT effective_from
  (2013-06-01) accepted (rate value correct for scope). 203 tests pass, 22 leakage.
  `check.ps1` green. Owner must verify the three fixtures against Angel One's calculator UI
  before merging the PR. The three `CMTR*.pdf` files in `A:\qp-data\` are NSE holiday circulars,
  not contract notes — ticket's "or a real contract note" clause lets us proceed with the
  calculator option; real contract notes can be added as a fourth fixture later.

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
