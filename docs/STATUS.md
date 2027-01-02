# STATUS: what is built, what works, what is broken

Written 2026-12-21 by the lead (orchestrator) after reading the repo, ADRs, ticket index, PR list,
the nightly logs and the guard hook. Everything here is either **verified** (I ran it or read it
this session, command named) or marked **unverified**.

## One-paragraph summary

The data foundation is real: 8.74 M daily price rows for NSE (2005 to 2026-12-21), checked against
official files, a security master, a cost and tax model that prices trades from 2005, and a nightly
job that fetches, checks and stores each day and collects news. **Nothing trades yet, not even on
paper.** There is no feature store, no strategy, no backtester, no risk engine and no paper engine.
Those are phase 1, and most of phase 1 is in the protected zone (needs owner mode).

## Update 2026-12-31: rules rewrite (P1-12)

The text below this section dates from 2026-12-21 and is out of date. P1-12 (rules rewrite fixes 1
to 15) merged into `main` on 2027-01-02 (#65, #68-#72, #74-#77). Fix 15 and the restart rule are
recorded but not enforced (P2-06). `scripts\windows\check.ps1` on merged `main` (77825fa): 3012
passed, 3 skipped. Nothing in the daily run places orders yet. Unverified: the advisor scorer on the
real data folder, and `KillSwitch.first_start`, which no command calls.

## Where things live (verified)

| Thing | Location |
| --- | --- |
| Repo | `A:\Quant Space\Quant Platform` (remote `Aryan-Bhendarkar/Quant-Platform`). The brief said `A:\Quant Platform`; that path no longer exists, the folder was moved at 21:28 on 2026-12-21 |
| Data | `A:\Quant Space\qp-data` (prices_daily 242 MB, `state.duckdb` 8.8 MB, logs, raw, checks) |
| Git identity | `Aryan Bhendarkar <bhendarkararyan@gmail.com>` in repo config; `gh` is logged in as `Aryan-Bhendarkar`. All 135 existing commits use it |

## Verified health (2026-12-21)

- `scripts\windows\check.ps1`: ruff clean, format clean, `mypy --strict` clean (40 source files),
  **823 passed, 3 skipped** in 82 s. (After I rebuilt the venv, see "Broken" item 1.)
- CI (`make check` on Linux) was green on PR #23.
- Nightly task "QuantPlatform Daily Run": state Ready, last run 2026-12-21 20:41, result 0,
  next run 2026-12-22 07:30. The 20:41 run processed 2 sessions up to 2026-12-21, fetched the
  official bhavcopy itself, read 83 news items and wrote 4 research points.

## What is built

| Area | State | Tickets / ADRs |
| --- | --- | --- |
| Toolchain: uv, ruff, mypy strict, pytest, hypothesis, pre-commit, CI | Done | P0-01 |
| Laptop setup, scheduler, GPU check | Done | P0-02, ADR 0006/0008/0009 |
| Daily run with catch-up, lock file, step log in `state.duckdb` | Done | P0-09 |
| Price ingestion (SmartAPI + official bhavcopy), 2005 to today | Done | P0-04, P0-12, P0-22 |
| NSE MCP nightly cross-check of stored closes | Done (see "Broken" item 2) | P0-14 |
| Verification against 71 official files | Partial: 1.3% sample, all 24 source-years flagged `verified` | P0-13 |
| Reference files and inbox importer | Built, ticket still says `review` | P0-10 |
| Security master (ids across renames) | Partial: 17.67% of 2005-01-03 traded value still `unknown` | P0-11 |
| Index membership (Nifty 50, Next 50, 100 match NSE; 500 has 3 unexplained differences) | Reduced scope, `review` | P0-06 |
| News and filings logger, RBI and SEBI feeds, Claude reads and summarises | Built, ticket `review` | P0-07, P0-17, ADR 0016/0018 |
| Cost model (`charges`, `settlement_charges`), priced from 2005-09-20; assumed rates flagged | Done | P0-03, P0-16, ADR 0015/0019 |
| Tax model (`tax`), STCG/LTCG from 2005, 2018 grandfathering | Done | P0-21 |
| Locked-holdout price loader (research cannot see data from 2025-01-01) | Done, protected | proposal 2026-12-11 |
| NSE polite-access transport (4 requests a minute, hard stop on 403/429) | Done | ADR 0017 |
| Protected-zone guard (hook + CODEOWNERS) | Done, see `docs/OWNER-MODE.md` | ADR 0005 |
| Feature store, strategies, backtester, decision engine, risk engine, OMS, paper engine, API, UI | **Not started.** `src/qp/{features,strategies,decision,risk,execution,api,monitor}` hold only an empty `__init__.py` | P1-xx, P2-xx |

## What is broken, risky or unverified

1. **The folder move broke the Python environment (found and fixed locally).** `A:\Quant Space`
   was created at 21:28 tonight, after the 20:41 run. The venv's command scripts (`pytest`,
   `mypy`, `ruff`, `qp`) held the old path and failed with "Failed to canonicalize script path".
   I rebuilt it with `uv sync --all-groups`; checks pass again. **Still open, needs Aryan:** the
   scheduled task still runs `A:\Quant Platform\scripts\windows\run_daily.ps1`, which does not exist
   now, and `run_daily.ps1` / `setup.ps1` derive the data folder as `<drive>:\qp-data`, i.e.
   `A:\qp-data`, not `A:\Quant Space\qp-data` (unverified whether `.env` sets `QP_DATA_DIR`; I may
   not read `.env`). **Tomorrow's 07:30 run will probably fail until one of these is fixed**: either
   move the folders back, or re-point the task and set `QP_DATA_DIR` in `.env`.
2. **The nightly stops itself too easily.** Failed runs seen in the logs: 12-15, 12-16 (twice),
   12-17 (five times), 12-20 (twice), 12-21 morning (twice). Causes: SmartAPI HTTP 403 rate limits;
   NSE MCP closes that differ from official files for about 4 of 250 stocks a day (fixed by P0-22);
   and the "3 sessions in a row not passed" rule, which counts a morning run's "incomplete: bulk
   quotes already past the session on a normal night" as a failure. It heals at the evening run,
   so no data is lost, but a run that fails loudly every morning is noise. Proposed: ticket P0-24.
3. **PR #23 is open and waits on a decision** (see `docs/OWNER-MODE.md` and the report): which long-term
   gains use the ₹1.25 lakh exemption first. Two real defects are recorded there: losses do not net
   across 2024-07-23, and 4% cess is missing.
4. **Tax is not complete for a real P&L.** See the 2026-12-22 update below (P0-23 in review); tax on
   non-equity funds such as LIQUIDBEES is not modelled (`tax()` raises).
5. **`docs/HANDOFF.md` was stale** (said "Status 2026-12-13, phase 0 on `integration/phase0`").
   Fixed in this PR.
6. **Branch protection is OFF on `main`** (`gh api .../branches/main/protection` returned 404).
   CODEOWNERS only blocks a merge when branch protection requires code-owner review, so today
   nothing on GitHub stops an unreviewed merge. ADR 0005 assumes it is on. Needs Aryan, one setting.
7. **Cost realism gaps:** some periods use assumed rates (ADR 0019); the 2005-01-03 to 2005-09-19
   window is unpriced; the ₹5 sell-leg brokerage floor and DP charge split need a real contract note
   (P0-20, owner task). Slippage (30 bps a round trip) lives in config, not in `charges()`.
8. **Data gaps:** security master `unknown` share (P0-11), Nifty 500 membership differences (P0-06),
   no corporate-action-adjusted prices yet (P0-05, so any momentum number today would be wrong
   around splits and bonuses), no liquidity universe (P0-15). **Until P0-05 and P0-15 land, no
   backtest on this data can be trusted.**
9. **Unverified this session:** I did not re-run the live nightly job, SmartAPI or the NSE MCP; the
   Claude news step ran in the 20:41 log (verified by reading it) but I did not check its output quality.

## Open tickets (from `docs/tickets/README.md`, verified by reading it)

- **Review (built, not closed):** P0-10, P0-11 (partial), P0-13 (partial), P0-06, P0-07, P0-17, P0-22
  (PR merged; ticket file still says review).
- **Todo, phase 0:** P0-15 liquidity universe, P0-05 corporate actions and adjusted prices, P0-08
  reproduce Nifty 200 Momentum 30, P0-18, P0-19, P0-20 (protected, needs a contract note).
- **Todo, phase 1:** P1-01 feature store, P1-02 strategy interface + trend filter, P1-03 validation
  harness (protected), P1-04 trial ledger / deflated Sharpe / CPCV (protected), P1-05 locked holdout
  (protected), P1-06 momentum, P1-07 portfolio construction, P1-08 risk engine (protected), P1-09
  OMS + paper adapter, P1-10 `qp` CLI, P1-11 risk-flag data.
- **Open PR:** #23 (P0-23 ticket and sources, docs only, CI green, mergeable). Its code half is protected.
- **Later phases** (P2 paper trading and UI, P3 live, P4 ML) are only listed, not ticketed.

## What waits on Aryan

| Item | Why |
| --- | --- |
| Decide PR #23's open question (exemption order), then merge | Changes tax numbers |
| Fix or confirm the folder move (task path, `QP_DATA_DIR`) | Nightly run |
| Turn on branch protection for `main` (require PR + code-owner review) | Safety net for protected files |
| Owner mode yes/no (see `docs/OWNER-MODE.md`) | P0-20, P0-23 code, P1-03, P1-04, P1-05, P1-08 are all protected |
| P1-03's **31 January 2018 closes**: the grandfathering rule needs each share's close on 2018-01-31 as `Trade.close_2018_01_31` or `tax()` raises. The prices exist in `prices_daily` for shares already trading then (unverified for each symbol), so the code can supply them; the open question is the Act says "highest price on 31 Jan 2018", and the model uses the close (owner decision 2026-12-17). Needs Aryan's yes in the P1-03 review | Tax on pre-2018 holdings |
| Manual NSE downloads left in `docs/owner-downloads.md` section D: the two emails (NSE Data & Analytics for historical bhavcopy price and permission; college library for CMIE/NSE access), plus monthly reference-file top-ups and the bulk bhavcopy files that ADR 0017 keeps as owner downloads. `uv run qp data todo` lists what is outstanding (I did not run it) | Better history, cross-checks |
| A real Angel One contract note | Confirms cost model fixtures (P0-20) |
| healthchecks.io URL in `.env` | Missed-run alerts |


## Update 2026-12-22 (later): P0-23 follow-up in review
- Short-term losses are now set off against long-term gains. FY 2026-27 rates and cess were read in the Income-tax Act, 2025 and Finance Act 2026 (unchanged). Assumed only from 2027-04-01 (and the cess before FY 2023-24). This replaces the two points in the update below.

## Update 2026-12-22: P0-23 in review
- Item 4 above (tax): 4% cess and loss netting across 2024-07-23 are built, awaiting merge. Still not modelled: surcharge, carry-forward, short-term loss against long-term gain, non-equity funds. Sales from 2026-04-01 use 2024 rates (marked assumed).

## Update 2026-12-21 late
- Merged: #23 (tax ticket and sources; owner decision recorded: 10% gains use the Rs 1.25 lakh limit first, code change waits for owner mode), #24, #25, #26, #27, #28.
- Scheduled task re-pointed to `A:\Quant Space\Quant Platform`. `.env` still names `QP_DATA_DIR=A:\qp-data` (the daily script printed it; I never read `.env`). A manual test run before the fix created a stray empty `A:\qp-data` (stopped; the real data was not touched). `run_daily.ps1` now prefers the data folder next to the repo and logs a warning. **Owner to do:** edit `.env` to `QP_DATA_DIR=A:\Quant Space\qp-data`, (the stray `A:\qp-data` folder no longer exists, checked 2026-12-22).
- Branch protection is now ON for `main` (see docs/OWNER-MODE.md). Item 6 above is resolved.
- Four stale git worktree registrations (old paths) were pruned; no files were removed.
- Tests: 860 passed, 3 skipped on main after the merges (825 + 35 new).
- 2026-12-22 update: Aryan fixed `QP_DATA_DIR` in `.env`. The 07:30 nightly run ended `status=0` (read from the log). The stray `A:\qp-data` is gone (checked). Review of PR #29 by a fresh risk/security reviewer: safe to merge; its findings on `owner_session.ps1` (owner mode stayed on in the launching window; unvalidated parameters) are fixed in this PR.

## Update 2026-12-26
#32-#34 and #42 are merged. #35-#40 are reviewed and wait for a code-owner approval.
See HANDOFF "review and fix run" for heads, verdicts, merge order and open faults.
