# Proposal: fixes from the review of PR #18 (P0-16)

- Date: 2026-12-17
- From: senior review of PR #18 (`ticket/P0-16-apply-rates`)
- Touches: `src/qp/validation/costs.py`, `src/qp/validation/holdout.py` and `config/costs.yaml`
  (all protected), so the owner applies it in owner mode (`$env:QP_OWNER_MODE=1; claude`)
- Status: applied (PR #18 and commit 741ac85), verified 2026-12-28. Items 1, 3, 4, 5 and 7 are in
  code, docs and tests; item 2 is in P1-03's acceptance criteria and ADR 0019 (the tear sheet itself
  is P1-03 work); item 9 is closed (P0-18 to P0-20). Item 6: `QP_CONFIG_DIR` is honoured only while
  pytest runs, deliberately narrower than proposed, so no process can move the holdout start.
  Items 8 and 10 were records, no change asked (the 24-hour rule is still not enforced).

PR #18 has green CI and merges cleanly, but each item below is a change inside the protected zone
that Claude may not make. None needs a new dependency.

## Fix before merging (money and gate correctness)

1. **`tax()` taxes an unmapped ETF as equity.** `costs.py:530-533` raises only when a symbol is
   mapped `other_fund_unit`. A symbol missing from `etf_instruments` falls through to equity rates,
   while `etf_instrument()` (`costs.py:220-225`) raises for the same symbol. Change `tax()` to
   require a mapped instrument for every trade whose symbol is not a share, or to call
   `etf_instrument()`. Test: an unmapped ETF symbol raises `CostsError`.
2. **A result that used an assumed rate can still pass.** `Charges.assumed` and
   `SettlementCharges.assumed` only label. Nothing makes a report or gate fail or flag. Add to
   P1-03's acceptance criteria (not code in this PR): a tear sheet lists every `assumed` line and
   its share of total cost, and a gate period priced mostly from assumed rates is reported as
   such. Brokerage before 2019-10-01 (`costs.yaml`, first `brokerage` block) is today's
   discount-broker schedule carried back and is not an upper bound; the comment says so, the
   ADR 0019 summary should say it as plainly.
3. **`_assumed()` and `rate_verification()` disagree** (`costs.py:242`, `costs.py:416-444`). The
   second raises on a block with no `verification`; the first treats it as not assumed. Make
   `_assumed()` raise the same way.

## Fix soon

4. **Title and scope.** "price costs from 2005" is not true before 2005-09-20 (`costs.yaml:93`,
   the first `exchange_fee` block; pinned in `tests/test_costs.py`). Say so in the PR title and in
   ADR 0019's Consequences, and decide whether 2005-01-03 to 2005-09-19 stays unpriced or gets an
   assumed `exchange_fee` block (highest rate seen, Rs 4 per lakh) like the other early components.
5. **The holdout guard is a static scan** (`tests/test_holdout.py:21-105`). It exempts all of
   `src/qp/data/`, covers only `research/` and `src/qp/`, and not `pipelines/` or `scripts/`. A
   loader added under `qp/data` bypasses the cap. Narrow `UNCAPPED` to the named files that need
   it (`store.py`, `update.py`, `verify.py`, `smartapi.py`, `third_party.py`), and add `pipelines/`.
6. **`holdout.py:20` finds `config/` by counting parent folders** (`parents[3]`). It fails closed
   (`HoldoutError`) outside a repo checkout. Take the path from one setting (`QP_CONFIG_DIR`,
   default the repo) so it is not tied to the layout.
7. **`charges()` accepts `instrument="share"` for an ETF** (`costs.py:262`), which overstates STT.
   Safe direction, but an ETF symbol should be priced through `etf_instrument()`; consider a
   `symbol=` argument that derives the instrument.

## Record, no change needed now

8. Karnataka stamp duty is assumed for every pre-2020 trade (`costs.yaml`, `stamp_duty`).
9. The ticket still has unticked criteria (the NSE-refusal-persistence item, contract-note
   reconciliation); close or move them before setting `done`.
10. `costs.yaml` says changes take effect 24 hours after the commit. Nothing enforces it.

## Test

`.\scripts\windows\check.ps1` passes; the new tests for items 1, 3 and 5 fail on the current code
and pass after the change.
