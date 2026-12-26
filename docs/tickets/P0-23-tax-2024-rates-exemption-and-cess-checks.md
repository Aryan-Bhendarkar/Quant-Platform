# P0-23: Tax: check the 2024 rates and the exemption, add the 4% cess

- Phase: 0
- Status: review
- Depends on: P0-21
- protected: owner-mode
- Spec: ADR 0015; CLAUDE.md rule 3
- Sources: docs/research/p0-23-tax-2024-sources-2026-12-17.md

## Goal

`tax()` matches the enacted 2024 law for every sale date, applies the long-term exemption once a
year to all long-term gains together, and includes the 4% health and education cess.

## What the sources found (read from the Gazette, see the sources note)

| Question | Answer | What it means for the code |
| --- | --- | --- |
| 1. Rates from 2024-07-23 | Confirmed: short-term 15% to 20%, long-term 10% to 12.5%, exemption Rs 1 lakh to Rs 1.25 lakh. By transfer date. FY 2024-25 has **one** Rs 1.25 lakh limit "on aggregate" of gains on both sides of the date. | The cost config already has these blocks and the FY-end exemption. They only lack a source and `verification`. No number changes. |
| 2. Exemption once a year | Already done: ten trades of Rs 20,000 in FY 2025-26 give Rs 75,000 taxable (Rs 2,00,000 - Rs 1,25,000), not ten separate exemptions. | Add tests that lock this in. No fix needed. |
| 3. Cess 4% | Confirmed in the Acts for FY 2023-24 to FY 2025-26. **Not in the model.** The `tax()` docstring says it is left out. | Add it. |

## Two defects found while checking (not in the owner's three, but in the same code)

1. **Losses do not net across 2024-07-23.** The long-term gains are put in one bucket per rate block,
   and each bucket is floored at zero on its own. A Rs 2,00,000 gain sold before 23 July and a
   Rs 1,00,000 loss sold after it net to Rs 1,00,000, under the Rs 1.25 lakh limit, so the law
   charges nothing. `tax()` reports `ltcg_gain` Rs 1,00,000 but taxes Rs 75,000 and charges
   Rs 7,500. The error overstates tax (the safe side) but it is wrong, and it makes the
   long-term line disagree with its own `ltcg_gain`. The same flooring applies to the short-term
   blocks, around 2008-04-01 and 2024-07-23. Long-term losses may be set off against long-term gains and
   short-term losses against both. Cross-set-off of a short-term loss against long-term gain is a
   modelling choice to decide in this ticket.
2. **Exemption order is the low-tax order.** The Act does not say which gains the exempt Rs 1.25 lakh
   comes off. The code uses the 12.5% gains first, which gives less tax by up to Rs 3,125 a year.
   An existing test (`test_fy_2024_25_splits_ltcg_by_sell_date_and_shares_fy_exemption`)
   asserts that order. **DECIDED by the owner, 2026-12-21: use the 10% gains first** (never
   understates tax). The code change is protected-zone (owner mode): update that one test and write
   the order into ADR 0015 in the same change.

## Acceptance criteria

- [x] The 2024-07-23 blocks in the cost config get a source comment and `verification`, pointing at
      `docs/research/p0-23-*`. No rate or limit changes.
- [x] Cess: a `cess_percent` block list (4%, earliest verified date, see the sources note), picked by
      the **sell date** as the other rates are. `TaxResult` gets a `cess` field and a
      `total_tax_with_cess`. The existing `total_tax` keeps its meaning (tax before cess), so every
      existing test passes unchanged. Whatever turns the tax into an after-tax return uses
      `total_tax_with_cess` (check the callers; today only the cost module and the tests call `tax()`).
- [x] Cess is 4% of tax, rounded to the paisa. Surcharge is still left out, so the cess is on tax
      alone, and the docstring says so.
- [x] Loss netting inside a financial year: gains and losses are totalled **before** the exemption
      and before any rate is applied. Long-term is netted across the 2024-07-23 line; the rate on
      the net is the sell-date rate of the gains it nets (state the rule in the docstring). Decide
      and test the short-term / long-term cross-set-off.
- [x] Exemption order: the owner decided on 2026-12-21 (10% gains first). Implement it, update the one test and write it in ADR 0015.
- [x] Tests, each failing first: (a) a sale on 2024-07-22 and one on 2024-07-23 take 15%/20% and
      10%/12.5%; (b) one financial-year total with gains on both sides uses one Rs 1.25 lakh limit, in
      both orders of trade; (c) the exemption is not per trade: many small trades in one year use
      it once; (d) a sale on 2025-03-31 and one on 2025-04-01 fall in different years and each
      year gets its own limit; (e) the cess on each of the above; (f) the loss across 2024-07-23
      case above gives zero tax; (g) a Hypothesis property: the long-term tax never exceeds
      12.5% of the gain, and never goes up when a loss is added.
- [x] Source the cess for FY 2026-27 onward, or mark it `unverified`. Finance Act 2026 and the
      Income-tax Act, 2025 (in force 2026-04-01) were not read; see the sources note. If a rate or
      section changed, a new block is added only with the enacted text.
- [x] `scripts\windows\check.ps1` passes. The golden backtest (`pytest -m golden`) is re-run, and the
      change in after-tax return is stated in the PR in plain numbers.

## Notes (2026-12-22)

- Netting: losses, then the exemption, come off the gains lowest rate first (ADR 0015 item 6).
- Cross-set-off (follow-up, 2026-12-22, owner decision): a short-term loss is set off against
  short-term gains, then long-term gains. A long-term loss only against long-term gains.
- Follow-up, 2026-12-22: the Income-tax Act, 2025 and Finance Act 2026 were read
  (`docs/research/p0-23b-*`). FY 2026-27 rates and cess are now `unverified` (read in the statute,
  never seen on a contract note), no number changed. `assumed`: before FY 2023-24 (cess) and from
  2027-04-01.
- From review: `tax()` now refuses a non-positive quantity, a negative cost, a nil sale price and
  a sale on or before the buy date.
- No caller turns `tax()` into an after-tax return yet; P1-03 carries the criterion.
- `pytest -m golden` covers charges only (unchanged). There is no golden backtest of returns yet.

## Out of scope

- Surcharge (depends on the owner's whole income) and the basic-exemption-limit adjustment.
- The new Income-tax Act 2025 section numbers, unless the sources show a rate change.

Owner mode only (`$env:QP_OWNER_MODE=1; claude`): it edits the cost config and the validation package.
