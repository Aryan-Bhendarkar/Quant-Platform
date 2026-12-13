# Handoff: where the build stands and what comes next

Read this first in every new Claude Code session, then `CLAUDE.md`. Update the "Status" and
"Last session" sections at the end of every session (`/continue` does this).

## Status (2026-12-13)

- **P0-11 built, in review** (`ticket/P0-11-security-master`, stacked on the P0-10 PR; merge after it):
  `qp data security-master`, tables in `A:\qp-data\reference\security_master\`. 4,110 securities,
  600 rename chains, 457 delisted. **Real-data check fails:** 17.67% of 2005-01-03 traded value is
  `unknown` (mergers are in no downloaded file); top 41 tickers by value would close it, each
  needing a sourced row in `src/qp/data/security_events.csv`. Evidence:
  `docs/research/p0-11-security-master-2026-12-13.md`.

- PRs #1–#9 all merged (latest: #8, P0-12). Open and waiting on the owner: **#10** (P0-07, docs
  only), **#11** (P0-06), **#12** (P0-10), and the ADR 0017 / tzdata PR from this session.
- Done: P0-01, P0-02, P0-03, P0-04, P0-09, P0-12, P0-14. In review: P0-06, P0-07, P0-10.
- **ADR 0017 (2026-12-12): low-rate automated access to NSE's websites is now allowed** — 4
  requests a minute through `qp.data.nse_web.nse_transport()`. See "Rules for autonomous
  sessions". This unblocks P0-16's evidence-gathering and most of `docs/owner-downloads.md`.
- **The cost model prices nothing before 2023-07-01.** Ticket **P0-16** backfills the dated table
  from circulars; **P1-03 is blocked on it** and must not be worked around. Since ADR 0017 a
  session can find and download those circulars itself (NSE's `/api/circulars` is a dated JSON
  index — `docs/research/nse-web-access-probe-2026-12-12.md`); only the `config/costs.yaml` edit
  still needs owner mode.
- `prices_daily` now holds 2005-01-03 to 2026-12-10 (8.74 M rows, 252 MB) with a `source`
  column: `nse_manual` (official files), `nsedata4me` (2005-2009), `tejhq` (2010 on). Two
  official days match exactly; TejHQ and NSEDATA4ME agree on every shared row
  (`docs/research/p0-12-history-import-2026-12-11.md`). Not yet verified for research: P0-13.
- Data verified against NSE: NIFTYBEES 2026-12-01 to 12-07 equal NSE's MCP server exactly;
  NSE's corporate-action files explain SmartAPI's adjusted 2005 prices but miss some 2005 events
  (`docs/research/p0-04-verification-2026-12-09.md`).
- Daily run: `market_data` (stored day, else inbox bhavcopy, else SmartAPI with the anchor check)
  and `nse_check` (previous session's closes vs NSE MCP). SmartAPI evening candles for
  2026-12-09/10 equal the official rows exactly.
- History decision: **ADR 0014** (verified third-party copies of NSE bhavcopy; survivor-only data
  can never pass a gate). Cost and tax decision: **ADR 0015**. NSE MCP servers are configured for
  Claude Code in `.mcp.json` (approve them on first use).

## Next tickets, in order

1. **P0-16** backfill the cost table from NSE circulars. Now the highest-value ticket: it is the
   only thing standing between us and P1-03's walk-forward, and ADR 0017 made its evidence
   fetchable. Do the search, download and candidate list in any session; the `config/costs.yaml`
   blocks need owner mode.
2. **P0-10** inbox importer and `qp data todo` — in review (PR #12).
3. **P0-11** security master (depends on P0-10).
4. **P0-13** verification. The ~60 bhavcopy files stay owner downloads (ADR 0017 clause 7 plus
   ADR 0014 keeping price history off NSE): generate the list, then stop and ask.
5. **P0-15** liquidity universe and SURVIVOR_ONLY stamp; then P0-05, P0-08. P0-06 is in review
   (PR #11) at reduced scope — **Nifty 200 is not in the marketcalls dataset**, which P0-08 needs.
7. P1 tickets in index order; **P1-11** (risk-flag data) before P1-08.
8. Check after the first evening runs: compare SmartAPI rows stored on the evening of their
   session with NSE MCP (closes final at 18:00 IST? ADR 0013), and read `checks/nse_mcp/`.

## Owner-only tasks (Claude cannot do these)

- Manual downloads in `docs/owner-downloads.md` **section C only** (the ~60 verification bhavcopy
  files). Sections A and B became fetchable by code under ADR 0017.
- The two emails in `docs/owner-downloads.md` section D.
- Owner-mode tickets (`protected: owner-mode`): start Claude Code with
  `$env:QP_OWNER_MODE=1; claude` and review every line.
- Secrets in `.env`, git identity, pushing to GitHub, merging PRs.

## Rules for autonomous sessions

- One ticket per branch, test first for money/risk/validation/execution/data-quality code,
  `scripts\windows\check.ps1` must pass, quant-reviewer agent before PRs touching data or signals.
- **NSE and NSE Indices websites (ADR 0017, owner decision 2026-12-12):** automated downloads are
  allowed at **at most 4 requests per minute** (one request, then wait ≥ 15 s), one at a time,
  never concurrently, at most 60 NSE requests in a run. Every request goes through
  `qp.data.nse_web.nse_transport()` — no direct `urllib`, `httpx` or Playwright against an NSE
  host. Cache under `QP_DATA_DIR/raw/nse/` and never re-fetch a file we hold. One honest
  `User-Agent`; never impersonate a browser or rotate agents, proxies or IPs. **A 403, 429 or
  captcha is a stop:** raise, write it under "Blocked", never retry around it. Bulk backfills
  (hundreds or thousands of files, e.g. the ~5,450 historical bhavcopy files) are still owner
  downloads, and price history still comes from the ADR 0014 third-party route.
- NSE MCP: ≤ 1 call per second, cache results, keep only `EQ`/ETF series, never call `force_gc`.
  It is a different service from the website and ADR 0017 does not change its limit.
- Third-party datasets: data only. Do not copy, vendor or run their code (NSEDATA4ME is GPL).
- Stop and write in "Blocked" below when a step needs the owner.

## Blocked (waiting for the owner)

- Review and merge PRs **#10** (P0-07 docs), **#11** (P0-06), **#12** (P0-10), and the ADR 0017 /
  tzdata PR from 2026-12-12. Known gaps are listed in each PR body; none is a blocker.
- Decide **ADR 0016** (news and filings source: hand-dropped files via P0-10's inbox, licensed
  vendor as fallback) — status `proposed` on PR #10.
- Decide the **news holdout question** (`docs/proposals/2026-12-12-news-data-and-holdout.md`).
  `holdout.start` is 2025-01-01 and collection starts now, so **every news row we will ever
  collect is inside the holdout** and rule 5 forbids research from loading it. Option 3 (a fixed
  cut date chosen now, before anyone looks at the data) is the most defensible. Needs owner mode:
  `config/validation.yaml`.
- **P0-16 now needs owner mode, not owner downloads.** The cost model raises `CostsError` for any
  date before **2023-07-01** (earliest `exchange_fee` block), so all three `must_include_periods`
  in `config/validation.yaml` and the §15 gate's 12-year minimum are unpriceable against ~22 years
  of prices. **P1-03's walk-forward is blocked.** Since ADR 0017 a session can search NSE's
  circular index and download the circulars itself, so the evidence half needs nobody; only the
  `config/costs.yaml` blocks need `QP_OWNER_MODE=1`. Broker blogs are still not citable evidence
  for a rate that prices real money, and no session may guess a historical rate to unblock itself.
  First item: the 2023-07-01 boundary is itself unsourced — the rate is right for the era but no
  circular is cited for the date, and sourced coverage really starts 2024-10-01.
- P0-03 is merged and nothing blocks it. Still worth doing when convenient: a real Angel One
  contract note would settle whether the ₹5 brokerage minimum really applies to sell legs (their
  calculator floors the buy leg only; we encode the published policy, both legs) and whether DP is
  ₹20 flat or ₹20 plus a separate CDSL component. Adding one as a sixth fixture row needs no code
  change.
- Proposal `docs/proposals/2026-12-11-holdout-capped-price-loader.md` (protected zone).
- Optional: protect `checks/nse_mcp/accepted.json` in the protect hook.
- Optional: delete `A:\qp-data\inbox\third_party\` (first manual copy; the pinned copy is in
  `raw/third_party/`) and `A:\qp-data\backup\prices_daily-before-P0-12` — P0-12 is merged, so both
  are now just disk.
- Decide: TejHQ updates daily from the official bhavcopy. Using it as the primary daily source
  (SmartAPI as fallback) would end the SmartAPI rate-limit failures; needs an ADR.
- Optional: India VIX before 2010-07-19, if NSE offers it.

## Last session

- 2026-12-12 (Claude Code): **ADR 0017 — NSE web access reopened, at 4 requests a minute.** The
  owner changed the standing rule: automated NSE downloads are allowed at a polite rate. Before
  writing the policy I checked whether NSE actually serves an honestly-identified client, because
  if it had demanded a browser-shaped request the whole change would have been worthless: three
  requests, 16–20 s apart, `User-Agent: qp-data/1.0` — the circular PDF came back HTTP 200 and
  `/api/circulars` returned 178 JSON rows with subject lines and direct links
  (`docs/research/nse-web-access-probe-2026-12-12.md`). **That means P0-16 can find its own
  evidence**, which is the shortest route to unblocking P1-03.
  New `src/qp/data/nse_web.py` is the single place the rate lives: `ThrottledTransport` paces NSE
  hosts, caps a run at 60 requests, refuses a constructor argument faster than the ADR, and turns
  401/403/429/451 into `NseBlockedError` (a stop, never a retry). 35 tests, all with an injected
  clock so nothing sleeps. One test scans `src/` and `pipelines/` and fails if any other module
  names an NSE host. `mcp.nseindia.in` is deliberately excluded — the MCP server keeps its own
  ≤ 1 call/second limit, and pacing it at 4 a minute would have broken it.
  Also declared **tzdata** in `pyproject.toml`: `qp.data.bhavcopy` uses Polars
  `convert_time_zone`, Windows ships no IANA database, and a fresh Windows venv failed 19 tests
  while Linux CI passed on the system copy. Declared for every platform on purpose, so CI and the
  trading machine use the same tz source.

- 2026-12-12 (Claude Code): **PR #9 merged; P0-12 brought up to date.** Replaced PR #9's
  description, which still described zero brokerage, three fixtures and an owner-verification
  table that no longer applied — materially wrong at merge time. Then merged `main` into
  `ticket/P0-12-third-party-history`: the only conflict was this file (and
  `docs/tickets/README.md`, which auto-merged), because both sides had rewritten Status, Blocked
  and Last session. Resolved as a union, dropping items both sides had left stale — "merge PR #6
  and #7", the `.env.example` commit, "download the history datasets" and "restart in owner mode
  for P0-03" are all done. No code conflict: P0-03 only added files P0-12 never touched.
  `check.ps1` green on the merge result.

- 2026-12-12 (Claude Code, owner mode, second pass): **three review findings on PR #9 fixed, and
  the quant reviewer then found more.** 240 tests pass (was 228), `check.ps1` green, and no golden
  charge line moved — the five round trips still reconcile within ₹0.02.
  - **The cost model prices nothing before 2023-07-01** (earliest `exchange_fee` block; the other
    components reach back further). Documented rather than patched: ADR 0015 Consequences,
    `test_earliest_priceable_date_is_pinned`, and `test_validation_gate_periods_are_not_yet_
    priceable` which reads the gate windows out of `config/validation.yaml`. New ticket **P0-16**
    backfills the table; P1-03 now depends on it and says explicitly not to skip sessions, default
    a rate or catch the error. **No rate was guessed** — the circulars need owner downloads.
  - `settlement_charges()` read its GST rate from whichever segment came first in the YAML. It now
    takes an explicit keyword-only `segment` and raises on an unknown one.
  - **Tax bug the reviewer caught:** the long-term test was `holding_days > 365`, so a hold of
    exactly 12 months across a leap year (buy 2024-01-01, sell 2025-01-01 = 366 days) was called
    long-term and taxed at 12.5% inside the ₹1.25 lakh exemption — **₹0 instead of ₹4,000** on a
    ₹20,000 gain. Now counted in calendar months per Section 2(42A); `config/costs.yaml` carries
    `holding_months_long_term: 12` in place of the days key. Selling on the 12-month mark is
    short-term (the law, and the conservative side of a tie).
  - Two silent defaults removed: a `gst` block missing `applies_to`, naming a component that does
    not exist, or a `dp_charge` block missing `gst_applies`, all used to quietly cut the charge.
    They now raise, which matters because P0-16 is about to hand-write many blocks by that route.
  - `charges(qty=True)` priced as qty=1 (`bool` is an `int`); both functions now guard it.
  - Honest-test cleanup: the DP test was a tautology comparing two identical calls. It now asserts
    what it can (linearity in ISIN count, no size parameter) and the property it cannot —
    that a caller passes distinct-ISIN counts — moved to a P1-09 acceptance criterion.
  - ADR 0015 corrections: it claimed a fills-ledger test that does not exist (`charges()` has no
    caller outside its own tests yet — now stated as a P1-03/P1-09 criterion), claimed
    contract-note parity in its title (calculator parity, note pending), said a ₹5,000 position
    costs "around 0.5%" round trip when it is **0.93%** (₹46.55; the figure feeds P1-07's minimum
    position size), and said nothing about **slippage** — 30 bps a round trip, larger than every
    statutory charge here combined, owned by the fill engines and now a §7 decision clause plus
    acceptance criteria on P1-03 and P1-09.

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
    (Superseded by the second pass above: 240 tests now, and three more findings fixed.)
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
  `check.ps1` green. (The "22 leakage" count in this entry was stale bookkeeping; it is 20, and
  no leakage test is cost-related.) Owner must verify the three fixtures against Angel One's UI
  before merging the PR. The three `CMTR*.pdf` files in `A:\qp-data\` are NSE holiday circulars,
  not contract notes — ticket's "or a real contract note" clause lets us proceed with the
  calculator option; real contract notes can be added as a fourth fixture later.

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
