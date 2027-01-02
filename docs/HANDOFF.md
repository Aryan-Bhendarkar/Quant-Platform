# Handoff: where the build stands and what comes next

Read this first in every new Claude Code session, then `CLAUDE.md`. Update the "Status" and
"Last session" sections at the end of every session (`/continue` does this).

## Status (2026-12-21)

Full picture in `docs/STATUS.md`; plan in `docs/ROADMAP.md`; team and ticket flow in `docs/TEAM.md`;
owner-mode explainer in `docs/OWNER-MODE.md`. Short form:

- Phase 0 data work is merged to `main` (PRs 1-22). PR #23 (P0-23 ticket + sources) is open, waiting
  on the owner's tax-exemption-order decision.
- Nothing trades yet. No feature store, strategy, backtester, risk engine or paper engine exist
  (empty packages). 823 tests pass (2026-12-21).
- **Repo moved** to `A:\Quant Space\Quant Platform`, data to `A:\Quant Space\qp-data` on 2026-12-21
  21:28. The venv was rebuilt (`uv sync --all-groups`). The scheduled task still points at the old
  path and `run_daily.ps1` defaults the data dir to `A:\qp-data`: **fix before the 07:30 run.**
- Price data to 2026-12-21; cost model prices from 2005-09-20; tax from 2005-01-03.
- NSE website access: ADR 0017, at most 4 requests a minute through `qp.data.nse_web`.

## Next tickets, in order

Unprotected (the autonomous run can do these without owner mode):
1. P0-24 (new): nightly run must not fail on a morning "NSE MCP incomplete" (see STATUS item 2).
2. P0-15 liquidity universe. 3. P0-05 corporate actions and adjusted prices.
4. P0-08 Nifty 200 Momentum 30 reproduction. 5. P1-01 feature store, P1-02 strategy interface.
6. P1-06, P1-07, P1-11, P1-10, P1-09 as dependencies allow.
Protected (owner mode): P0-20, P0-23 code, P1-03, P1-04, P1-05, P1-08.

## Owner-only tasks (Claude cannot do these)

- Owner-mode tickets: start with `$env:QP_OWNER_MODE=1; claude` and review every line.
- The two emails in `docs/owner-downloads.md` section D.
- Secrets in `.env`, git identity, merging PRs.
- After an NSE MCP refusal (ADR 0023): check why, then `uv run qp data nse-mcp-clear`. Until then
  no MCP request is sent; `qp data nse-clear` does not clear it.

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

- 2026-12-21 late: edit `.env` QP_DATA_DIR to `A:\Quant Space\qp-data` (the stray `A:\qp-data` is already gone, checked 2026-12-22); merge PRs by hand (branch protection is on); start owner-mode sessions with `scripts\windows\owner_session.ps1`. Owner decisions made: owner mode option B; exemption order = 10% gains first (P0-23 code, protected).
- **Owner mode:** apply the P0-16 rate proposal. Then choose whether to use upper-bound
  assumptions for stamp duty, service tax, SEBI fee and pre-2019 brokerage. Until then 2008 cannot
  be priced and P1-03 cannot pass its gate.
- Optional: a real Angel One contract note (sixth cost fixture).
- Proposal `docs/proposals/2026-12-11-holdout-capped-price-loader.md` (protected zone).
- Optional: India VIX before 2010-07-19; TejHQ as primary daily source (needs an ADR).

## Last session

- 2027-01-02: **P1-12 merged** (#65, #68-#72, #74-#77), on Aryan's word, each after an Opus review
  and green CI; no admin bypass was needed. `check.ps1` on merged `main`: 3012 passed, 3 skipped.
  Holdout rules proposed (#78, `docs/proposals/2027-01-02-holdout-rules.md`). **Next:** build order
  step 4, the practice stage. **Before filing January's NSE files:** fix the advisor scorer's
  coverage dating; until then file fresh 2026 and 2027 corporate-actions downloads together, then
  run `qp data actions` at once. The entry below was written before the merge.
- 2026-12-31: **P1-12 built, waiting on the owner's review and merge** (nine stacked PRs, merge in
  this order: #65, #68, #69, #70, #71, #72, #74, #75, #76, then this record). Each code PR carries
  the verifier's and the risk reviewer's sign-off. Owner decision (ADR 0027): unchecked closing
  prices alert and are retried, with no halt; after 5 trading days buys stop and nothing is sold.
  **Before January's NSE files are filed:** fix how the advisor scorer dates its action coverage
  (#76, known limits), and file the 2026 and 2027 corporate-actions files together. **For build
  order step 4:** call `KillSwitch.first_start` with paths taken from the same source as the `Oms`,
  and supply `unchecked_sessions`, `merged`, `ex_dates` and `bands` to the order system
  (`main` now keeps NSE's price band list, `qp.data.price_bands`; it is not wired to `bands`).
- 2026-12-30 (evening): dated sector rows for 313 securities NSE's list does not label; coverage is
  100% for every month of 2005-2024. Live money is off the table for now (owner); live size is
  undecided. The owner started the owner-mode session for P1-12.
- 2026-12-30 (later): imported the real Nifty Total Market list (750 symbols, fetched once through
  `nse_web`). Sector coverage is 56-89% for 2005-2019, 92% in 2020, 95-99% for 2021-2024; the rules
  need 95%, and 313 of 705 companies in the universe have no label. Owner decisions: paper at
  Rs 10 lakh; a restart with a written reason is not a manual override. **Waiting on the owner:**
  start the rule fixes with `.\scripts\windows\owner_session.ps1 -Ticket P1-12 -Slug rules-fixes`;
  the live starting amount; which tools to install.
- 2026-12-30: **Merged:** #62 sector labels with a dated override list; the morning advisor (opinion
  only, no price access). Written: `docs/research/rules-rewrite-2026-12-29.md` (signed off by an
  Opus reviewer; the owner asked for review and then approval) and
  `docs/research/self-improving-platform-plan.md`. **Waiting on the owner:** download the NSE
  Nifty Total Market constituent CSV and run `qp data sectors import FILE`; owner-mode sessions for
  rules fixes 1-15, the research fence and candidate registry, and
  `docs/proposals/2026-12-30-advisor-scoring.md`; capital for paper and live (Rs 1 lakh or 3 lakh);
  whether a documented restart counts as a manual override; which tools to install (NSE MCP first);
  the T-bill series. Labels are not yet fit for a backtest (stand-in coverage 61-73%, need 95%).

- 2026-12-22 (lead, end of run): **Merged to main (admin-merge, owner authorised):** #29 docs and owner_session hardening, #30 P0-05 corporate actions / adjusted prices, #31 P0-23 tax (cess, loss netting, 10%-first exemption; protected code identical to the owner session's signed-off diff). 1039 tests pass on the merged result. Branch protection is ON: every other PR waits for Aryan's click.
  - **Rule 5 accepted by owner (conditional on no harm to backtests):** 2025-26 facts only rescale units and route old actions to their company (reviewed at 5 asof dates). See the P0-05 ticket.
  - **Owner mode:** Aryan runs `scripts\windows\owner_session.ps1 -Ticket <id>` himself for protected tickets (`A:\Quant Space\qp-owner-3` belongs to the owner session; do not touch its files). Protected: P1-03, P1-04, P1-05, P1-08, P0-20, survivor-only gate proposal (docs/proposals/2026-12-21-survivor-only-gate.md).
  - **Parallel unprotected work, one git worktree + branch + PR per ticket, each needs a fresh opus verifier before the PR** (`.claude/agents/verifier.md`; restart the session so the named agents load): P1-01 feature store; P1-11 risk-flag data; P0-19 keep an NSE refusal. Blocked for lack of data: P0-08 (no Nifty 200 membership held), `qp data check` (no NSE holiday lists 2005-2025; only 2026 held), 1,615 unexplained >40% moves and 548 inferred rows need the owner.
  - **Open for Aryan:** holiday lists 2005-2025 (location?), the two emails in docs/owner-downloads.md, a real Angel One contract note, P1-03's 2018-01-31 close decision, merge new PRs.
  - Procedure that worked: sonnet builder in background with a self-contained brief -> lead re-runs `scripts\windows\check.ps1` -> opus verifier on the uncommitted diff -> narrow fix pass -> lead spot-checks real rows -> commit, push, PR. Max 3 verifier rounds. Never weaken a test; mark unverified things unverified.

- 2026-12-22 (owner mode): **P0-23 follow-up to review.** A short-term loss now comes off long-term
  gains too (after short-term gains). FY 2026-27 rates and cess read in the Income-tax Act, 2025
  and Finance Act 2026: unchanged, no longer marked `assumed`. This replaces both open points in
  the entry below.
- 2026-12-22 (owner mode): **P0-23 to review.** `tax()` adds the 4% cess (`total_tax_with_cess`),
  nets losses across 2024-07-23 and uses the exemption on 10% gains first. Owner to decide: a
  short-term loss is not set off against a long-term gain (overstates tax). Sales from 2026-04-01
  use 2024 rates, marked `assumed`: read Finance Act 2026 before relying on them.

- 2026-12-22 (lead): PR #30 P0-05 partial (corporate actions, point-in-time adjusted prices, `qp data check`; 3 verifier rounds, 992 tests). `qp data check` still FAILS on real history: 1,615 unexplained >40% moves (548 look like clean ratios, inferred, never applied) and no NSE holiday lists 2005-2024. Open for the owner: accept holdout-period corporate-structure facts (rule 5 reading), review the inferred rows, supply holiday lists. Next: P1-01 feature store (needs P0-05 merged) or P0-08.

- 2026-12-21 (lead, later): PR #25 P0-24 (late-run NSE check, verifier PASS); PR #26 P0-15 partial (liquidity universe + coverage stamp; verifier PASS WITH FINDINGS, fixed). Open: Nifty 200 overlap (no data), monthly table not written, gate refusal needs owner mode (proposal 2026-12-21-survivor-only-gate), HANDOFF's 17.67% unlinked figure did not reproduce (0.0 tested at 5 dates). Next: P0-05 corporate actions.

- 2026-12-21 (lead, no owner mode): read the whole repo; wrote STATUS, ROADMAP, TEAM, OWNER-MODE;
  added seven subagents in `.claude/agents/`; rebuilt the venv broken by the folder move;
  `check.ps1` green (823 passed, 3 skipped). Protected zone untouched.

- 2026-12-17 (Claude Code, owner mode): **P0-21 done.** `tax()` now prices any sale from
  2005-01-03: STCG 10% to 2008-03-31 then 15%, LTCG exempt to 2018-03-31 then 10% over Rs 1 lakh,
  from saved sources (`docs/research/p0-21-tax-sources-2026-12-17.md`, files in
  `QP_DATA_DIR/raw/tax/`). Owner decision: the 2018 grandfathering rule is modelled exactly
  (ADR 0015 item 9), using the 2018-01-31 **close** where the Act says highest price.
  Open for P1-03: something must supply `Trade.close_2018_01_31`, or `tax()` raises. The income
  tax department's site answered 403 to an honest request and was not retried.

- 2026-12-17: **nse_check was blocking every daily run.** SmartAPI's interim candles for 2026-12-11
  held last-traded prices, not official closes, for ASTRAMICRO (1794.0 vs 1784.4) and BALUFORGE
  (512.5 vs 513.4); about 4 of 250 stocks a day differ this way (also 4 on 12-16). Fixed by
  fetching the official bhavcopy for 12-11, 12-14, 12-15 and 12-16 (4 paced NSE requests) with
  `qp data fetch` and importing them with `qp data update --date`; none of the days conflicted.
  Open: the daily run should fetch the previous session's official file itself, or the
  check will stop it again every few days. PR #19 reviewed twice and fixed (news runs after the
  sessions); PR #18's findings are in `docs/proposals/2026-12-17-p0-16-review-findings.md`
  (protected zone, owner mode).
- 2026-12-17 (Claude Code, owner mode): applied the PR #18 review findings
  (`docs/proposals/2026-12-17-p0-16-review-findings.md`): `Trade` now states its instrument and
  `tax()` refuses an unmapped or mislabelled ETF; `charges(symbol=...)`; assumed/unstated
  verification raises everywhere; holdout guard lists files, not folders, and scans `pipelines/`;
  `QP_CONFIG_DIR`. Follow-ups (2026-12-17): `QP_CONFIG_DIR` now works only under pytest; the
  2005-01-03 to 2005-09-19 window stays unpriced; `research/` is confirmed free of `security_master`
  and `universe_membership`; P0-16's unticked criteria moved to P0-18, P0-19 and P0-20.

- 2026-12-13: combined P0-06, 07, 10, 11, 13, 16 and ADR 0017. Downloaded 69 verification files,
  3 index releases and 56 circulars at 4 a minute with no refusals. Decisions: ADR 0016 accepted;
  news is collected, not researched, so the price holdout stays clean.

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

## Update 2026-12-22 (parallel work)
Three PRs wait for Aryan's merge click, each built by a sonnet builder, checked by an independent opus verifier, findings fixed: #34 P1-11 risk flags (partial; REG_IND history, price bands, results calendar not held), #35 P1-01 feature store (after merge run `qp features build` to refresh), #36 P0-19 NSE refusal (ADR 0021 proposed: block never expires until `qp data nse-clear`). Still open for Aryan: 2005-2025 holiday files (only 2026 found), owner-mode tickets P1-03/04/05/08, P0-20.


## Update 2026-12-22 (lead, second run)

The session's safety check blocked the admin merge, so this run merged nothing. The entry below is
the later state and replaces its merge order.

## Update 2026-12-26 (lead, review and fix run)

**Merged:** #32, #33, #34, #42 (NSE 2027 holidays). The laptop's `main` checkout, which the nightly
task runs from, was fast-forwarded to include them.

**Open, reviewed, waiting for a code-owner approval** (`main` needs one and an author cannot give
it). Both reviews were run at the head named; a later commit voids them.

| PR | Head | Base | verifier | risk-security |
|---|---|---|---|---|
| #35 P1-01 features | 52cae4e | main | SIGN-OFF | SAFE |
| #36 P0-19 NSE refusal | 6ea43d1 | main (has an earlier #35 commit) | SIGN-OFF | gaps, none blocking |
| #37 P1-02 strategy | 66f1109 | #35 | SIGN-OFF | gaps, none blocking |
| #38 P1-06 momentum | 592028c | #37 | SIGN-OFF | gaps, none blocking |
| #39 REG_IND download | 91bef1d | #36 | SIGN-OFF | SAFE |
| #40 P1-07 portfolio | f0c1b83 | #37 | SIGN-OFF | gaps, low only |

**Merge order:** #35, then #36 and #37. Then #39 (after #36), #38 and #40 (after #37). Before merging
a stacked PR, check its base says `main`. After #35, run `uv run qp features build` if the store is
not `v3` (it was rebuilt from 52cae4e: 69,647,721 rows).

**Before any backtest:** the NIFTYBEES 10:1 split of 2019-12-19 is not applied, so the trend filter
gives no view for 252 sessions, including March 2020.

**Before paper trading:** #38 needs a minimum eligible share of the universe (a partial data day can
still give a top 25); #40 needs the two low gaps in its description settled.

**Owner decisions:** ADR 0021 (a refusal never expires); P1-07's defensive-mode, exemption and
averaging-down choices, and its 20% unpriced-book threshold; a sector data source.

**Other follow-ups:** P0-25 (NSE MCP retries a 403/429); demergers milder than x0.22 are caught only
if NSE's files list them (feature `v4`, ADR 0022; run `qp data actions`, then `qp features build`);
a full feature build peaks near 3.8 GB.

## Update 2026-12-26 (lead, gaps run)

**Merged by the owner:** #32 to #42, so all of them are on `main` (#38, #39 and #40 by way of their
base branches). Full check on that `main`: 1737 passed, 3 skipped. This replaces the merge order above.

**Gap fixes, each reviewed by a fresh opus agent, waiting for a PR and the owner's merge:**
- `fix/review-gaps` (this branch): volatility floor `VOL_FLOOR = 0.10` for sizing; a `safe_etf`
  passed in `delisted` is not bought; momentum gives no view when under 80% of the universe is
  eligible; a mistyped REG_IND file name now raises. Full check: 1748 passed, 3 skipped.
- `fix/niftybees-split` (5fcc202): applies the 2019-12-19 10:1 split from a third-party record
  (`corporate_actions_recorded.csv`, ADR 0022). Merging it is the owner's confirmation of that
  record. Afterwards run `uv run qp data actions`, then `uv run qp features build`.

The late-fetched flags file was already dated correctly; no change.

**Still open:**
- Nothing passes `delisted` to `construct()`: no unprotected code calls it. P1-03 (owner mode) must;
  `security_master.securities_as_of()` can supply the list.
- After any flag-file error the previous tables stay in force until stale, so a misnamed correction
  can read a corrected stock as clear for one session. Names without "reg...ind" are ignored.
- Momentum and the trend filter give no reason with "no view", so repeated partial data is silent.

## Update 2026-12-27 (gap run)

**Merged:** #43 to #46. `main` is protected again (1 code-owner approval, `check`, no force-push or
deletion, admin bypass on). Features were rebuilt; NIFTYBEES has no gaps in 2019-2020.

**Open for the owner's merge:** #47 NSE findings, #48 phase 0 gaps, #49 data safety, #50 signal
reasons, and this note. The four code branches merged locally without conflicts: 2019 passed,
3 skipped.

**After merging, in this order:** pull `main`, then `uv run qp data actions`,
`uv run qp features build`, `uv run qp data security-master`, `uv run qp data liquid-universe`.

**Needs a decision before 2026-12-29:** the nightly NSE cross-check ends `incomplete` when NSE's bulk
quotes are already past the previous session. Three sessions in a row without a pass fail the run.

**Protected, not touched (owner mode):** P1-03, P1-04, P1-05, P1-08, P0-20, the P0-16 rate proposal,
the holdout loader proposal, the survivor-only gate proposal. P1-09 and P1-10 wait on them.

**Owner decisions:** ADR 0021 and 0023; the demerger rule (#49); plan usage for news (#48); P1-07
defensive mode, exemptions, averaging down and the 20% unpriced-book threshold; a sector data source;
look at the P1-02 chart.

**Needs data or the owner:** about 39 sourced merger rows (P0-11); Nifty 200 history (P0-08, P0-15);
2005-2025 holiday files; 1,616 unexplained moves (P0-05); price bands, board meetings and REG_IND
history (P1-11); the ASAHIINDIA membership date (P0-06); a contract note; the two emails.

**Waits on time:** seven clean nightly runs (P0-24); five sessions of plan usage (P0-17).

## Update 2026-12-27 (later): merged and applied

**Merged:** #47 to #51. **Ran after pulling, all succeeded:** `qp data actions` (27,847 rows),
`qp features build` (v4, 69,578,343 rows; NIFTYBEES has no gaps in 2019-2020),
`qp data security-master` (17.07% of 2005-01-03 traded value still unknown), `qp data liquid-universe` (47,200 rows).

**Merging rule changed** (docs/OWNER-MODE.md): the lead merges after an Opus sign-off and green CI;
protected files still need Aryan. This replaces "merge PRs by hand" above.
`.claude/skills/finish-ticket` still says to wait for the owner; it is protected, so only Aryan can
change it.

**Still needed before 2026-12-29:** the decision on the nightly NSE cross-check (above).

**Decided and built (ADR 0024):** the nightly cross-check change asked for above. A partly verified
night is degraded, never a pass. Check `lag_only` in the first evening report after the merge.

## Update 2026-12-28 (protected tickets, one-day owner-mode lift)

Aryan lifted owner mode for this day. The GitHub code-owner rule was switched off only for each
protected merge and restored at once; after every restore the branch protection matched the record
taken before (`A:\Quant Space\owner-lift-2026-12-28\`). The local hook was not active in that
session and no guard file was changed. Every merge had green CI and an Opus sign-off.

**Merged:** P0-20 (#54), P1-08 (#55), P1-03 with the survivor-only gate (#56), P1-04 (#59),
P1-05 (#60), P1-10 (#58), P1-09 (#57). The P0-16 rate proposal and the holdout-loader proposal were already applied
(checked row by row, status lines updated). P1-10 and P1-09 also edit protected files (`guard.py`, the
holdout guard list; `backtest.py`) under the same lift. Tickets stay at `review`; unticked boxes are
listed in each ticket.

**Result so far: nothing passes the gate.** The index trend filter, 2006-2024: Sharpe 0.36
(Nifty 50 TRI 0.69), CAGR 4.9% (13.0%), max drawdown 52.4%, deflated Sharpe 0.27 at 34 trials
(needs 0.95; the ledger now holds 54). Momentum has not been run on real data. The holdout has
never been opened.

**Rules to know now**
- Do not run `qp validate` in the `Quant Platform` checkout: it appends to the trial ledger there
  and can block the next pull. Use a research worktree and commit its rows.
- `qp kill` from any checkout beside `qp-data` halts the real folder, whatever `QP_DATA_DIR` says.
  Restarting needs the full restart documents.
- Merge `config/` changes only through a PR merge: a fast-forwarded old commit skips the 24-hour delay.

**Needs a decision from Aryan**
1. Read the trend-filter tear sheet (P1-03 and P1-04 real-data boxes).
2. Deflated Sharpe variance floor: keep the house rule, or the paper's variance (about 0.86, still a fail).
3. Sharpe uses a risk-free rate of 0; a series is needed for excess returns.
4. Holdout: "one look per strategy name"; how to declare a new version; whether a qualified pass may
   be opened; what result counts as a pass; minimum holdout length.
5. A sector data source: without it the risk gate rejects every share buy and momentum stays at 30%
   invested.
6. Risk engine: "halve exposure" means 50% of equity; which REG_IND flags block; NIFTYBEES against
   the 10% cap; exits frozen on a reconciliation-mismatch or stale-data kill; 25% turnover with 15
   names can stop a small account from ever starting; equity peak after a restart.
7. Paper orders: a holding with no EQ row cannot be sold, blocks all buys and leaves the drawdown
   trigger unevaluated; an unverified close blocks exits, kill-switch sells included.

**Needs data from Aryan:** a contract note (P0-20); official files for six stop-day ETF prints;
holdout-period corporate actions checked against exchange notices before any first look.

**Fix before any holdout look:** unfiled splits in single stocks pass silently; a gap in the middle
of the action files is not detected.

**Fix before orders are wired into the daily run:** a buy on a consolidation day can be up to 10
times the approved value and a 2:1 split day sells half (paper and backtest); `qp run daily` typed
by hand and `qp kill` can use different data folders; `qp.decision` reads the risk limits without
the 24-hour delay; the backtest should share `qp.decision.limits`.

**Also worth doing:** add `src/qp/decision/limits.py` and `stops.py` to CODEOWNERS and the hook (they
decide backtest fills). A new data folder reads HALTED until the kill switch is restarted once.
The nightly task does not yet call the risk engine or the order code.
