# ADR 0015: One cost and tax function for every trade, dated rates, Angel One calculator parity

> Parity is against Angel One's **brokerage calculator**, verified 2026-12-12. Contract-note parity
> is still outstanding: no contract note has been reconciled, so the title claim is calculator-level
> only. See Consequences.

- Status: accepted
- Date: 2026-12-11 (rates corrected 2026-12-12 after calculator verification; tax history and the
  2018 grandfathering rule added 2026-12-17, P0-21)
- Evidence: Angel One brokerage calculator (angelone.in/calculators/brokerage-calculator), driven
  with Playwright on 2026-12-12 over five round trips and written up in
  `docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`; NSE circulars on
  transaction charges, SEBI turnover-fee notifications, Finance Act 2024 (STCG/LTCG), Indian
  Stamp Act 2020 uniform duty (effective 2020-07-01).

## Context
A backtest, paper fill and live fill must all compute charges the same way, or realised P&L will
drift from the broker's contract note. Costs change (SEBI cuts the exchange fee, the stamp duty
is unified, the Finance Act raises CGT rates); old backtests must keep using the rates that were
in force at the time, otherwise a historical signal looks cheaper or more expensive than it was.

The owner trades on NSE cash equity delivery through Angel One, which charges the lower of ₹20 or
0.1% of turnover per executed order, with a ₹5 minimum. (The first cut of this ADR said Angel One
charges zero brokerage on delivery. That was wrong, and the calculator verification on 2026-12-12
caught it: a ₹1.5 lakh round trip was modelled at ₹338.56 against an actual ₹409.70, 21% light.
Understating costs inflates every backtest's net return, which CLAUDE.md rule 3 exists to prevent.)
On top of brokerage: STT, stamp duty, the exchange transaction charge, the SEBI turnover fee, the
NSE Investor Protection Fund Trust (IPFT) levy, the depository (DP) charge on sells, and GST on the
broker-, exchange- and depository-controlled components.

## Decision
1. **One function, one source of truth.** `qp.validation.costs.charges(side, qty, price, segment,
   on_date, instrument=...)` returns the breakdown and total. Backtests, paper and live all import it.
2. **Dated rate table in `config/costs.yaml`.** Every rate carries an `effective_from` date. The
   function picks the block whose `effective_from <= on_date`. Missing coverage raises
   `CostsError` (never a silent default). Coverage: brokerage `min(₹20, 0.1% × turnover)` floored
   at ₹5 per order, from 2019-10-01; STT on shares from 2005-06-01; exchange transaction charge from
   2005-09-20; IPFT contribution from 2006-12-01; stamp duty 0.015% on buy from 2020-07-01; SEBI
   turnover fee from 2009-07-01 (₹10, ₹20 from 2014-05-23, ₹15 from 2017-04-01, ₹10 from
   2019-04-01, per crore); GST 18% from 2017-07-01; DP charge ₹20 per selling ISIN per day
   from 2019-10-01. The exchange, IPFT and STT histories come from NSE circulars, the SEBI fee from SEBI (P0-16; files and
   SHA-256 in `docs/research/p0-16-rate-sources-2026-12-13.md`). Where the transaction charge was
   slabbed by volume, the highest slab is used. Periods with no source, stamp duty before
   2020-07-01 and STT on fund units are covered by ADR 0019, which extends this list.
   Each block of the segment table carries a `verification` field (`calculator`,
   `calculator_combined`, `unverified`, `assumed`) that `rate_verification(segment, on_date,
   instrument=...)` returns, so a
   tear sheet can say which rates it used were never observed. The calculator takes no date, so
   the function answers `unverified` for every day before `calculator_checked_on` (2026-12-12).
3. **Decimal money, paisa rounding.** All math uses `decimal.Decimal`. Each returned line is
   rounded to 2 dp with `ROUND_HALF_UP`. GST is computed on the unrounded sum of its base
   components, then rounded. The returned `total` equals the sum of the rounded lines.
   Angel One's calculator computes in JavaScript doubles, so half-paisa ties round by the float's
   bit pattern (`0.305 → 0.30` but `1.725 → 1.73`). This module is deliberately **not**
   bug-compatible: a `Decimal` implementation is strictly more correct. The residual gap is at
   most ₹0.02 on a round trip, inside the ticket's ₹0.05-per-order tolerance.
   The ₹5 brokerage floor is applied to **both** legs, matching Angel One's published pricing
   text. Their calculator floors the buy leg only; that is judged a calculator bug, so the model
   charges more than the calculator on a sell leg below ₹5,000 turnover. A real contract note is
   the tiebreaker and is still outstanding.
4. **Only allowed segment is `NSE_EQ_DELIVERY`.** The function rejects anything else with a
   `CostsError`, matching risk rule 9 (no F&O, no intraday). Extra segments are added by a
   future ADR if the owner widens the mandate.
5. **DP charges are not per-order.** They are per-ISIN-per-sell-day, so they live in
   `settlement_charges(sell_isins, on_date)`, not in `charges()`: two sells of one scrip on one
   day pay the charge once. GST applies to it (verified: leaving DP out of the GST base lands a
   round trip ₹3.60 low). A full round trip therefore costs
   `charges(buy) + charges(sell) + settlement_charges(1)`, and that is the sum that reconciles
   against the calculator.
6. **Tax function.** `qp.validation.costs.tax(trades)` groups trades by the FY of `sell_date`,
   classifies each trade by holding period (**more than 12 calendar months** = long term, per
   Section 2(42A)) and picks the STCG/LTCG
   **rate per trade** using `sell_date`. This handles the Finance Act 2024 mid-FY transition
   (2024-07-23): pre-cutoff FY 2024-25 sells pay STCG 15% / LTCG 10%; post-cutoff pay STCG 20% /
   LTCG 12.5%. The FY-wide LTCG exemption uses the FY-end block (₹1.25L for FY 2024-25 and
   later; ₹1L before), one limit for the year's gains on both sides of 2024-07-23 (the Act's
   "aggregate"). Inside a financial year, losses and then the exemption come off the gains
   **lowest rate first** (P0-23). For the exemption this is the owner's decision of 2026-12-21
   (10% gains before 12.5%): the Act does not fix the order and this one never understates tax.
   Losses follow the same order within each kind. A long-term loss is set off against long-term
   gains only. A short-term loss is set off against short-term gains first and what is left of it
   against long-term gains (owner decision 2026-12-22; s.70(2) and (3) of the 1961 Act, s.108(2) of
   the 2025 Act; sources in `docs/research/p0-23b-*`). Short-term first because it is taxed higher,
   and the law lets the taxpayer choose. Each rupee left is taxed at its own sell date's rate.
   Exempt (pre-2018-04-01) long-term gains and losses are outside the computation.
   The threshold is counted in **calendar months, not 365 days**. Days got it wrong across a leap
   year: buy 2024-01-01 and sell 2025-01-01 is exactly 12 months but 366 days, so it was called
   long-term and taxed at 12.5% inside the ₹1.25 lakh exemption — ₹0 instead of ₹4,000 on a
   ₹20,000 gain. Selling exactly on the 12-month mark is short-term (the law, and the conservative
   direction on a tie).
7. **Slippage is not in this module.** `config/validation.yaml`'s `costs.slippage_per_side`
   (15 bps) is applied by the backtest and paper fill engines, because it depends on the fill
   price rather than on the rate table. It is deliberately *outside* `charges()` but it is **not
   optional**: at 30 bps a round trip it is larger than every statutory charge here combined
   (~27 bps), so a cost total that omits it is roughly half the real figure. P1-03 and P1-09 each
   carry an acceptance criterion that the tear sheet's cost total includes it. The module docstring
   lists this and the other exclusions (demat AMC, CGT surcharge, charges as a deduction from
   gains, carry-forward).
8. **Cess in `tax()`, surcharge not (changed by P0-23).** The 4% Health and Education Cess does
   not depend on income, so `TaxResult` carries `cess` and `total_tax_with_cess`; `total_tax` stays
   the tax before cess. An after-tax return uses `total_tax_with_cess`. Surcharge depends on the
   owner's total income and stays out, so the cess is on the tax alone. The cess is picked by sell
   date from `tax.cess_percent`: read in the enacted Acts for FY 2023-24 to 2026-27, and
   `assumed` before and from 2027-04-01, which `TaxResult.assumed` reports (ADR 0019). The
   capital-gains rates and exemption for FY 2026-27 were read in the Income-tax Act, 2025
   (ss.196, 198; not amended by Finance Act 2026). From 2027-04-01 they are carried forward and
   marked `assumed`. `unverified` means read in the statute, never seen on a contract note.

9. **Tax history from 2005, and the 2018 grandfathering rule is modelled exactly (owner decision,
   2026-12-17).** `tax()` works for any sale from 2005-01-03. Short-term gains on shares with STT
   paid are 10% to 2008-03-31 and 15% from 2008-04-01; long-term gains are exempt (section
   10(38)) to 2018-03-31 and 10% above Rs 1 lakh a year from 2018-04-01 (section 112A). An exempt
   period is a block marked `exempt`, so `tax()` reports no taxable gain rather than a gain taxed
   at 0%. Each rate and its source sentence is in `docs/research/p0-21-tax-sources-2026-12-17.md`,
   marked `unverified` (a statute or Bill memorandum, never seen on a contract note).
   For a **long-term** sale on or after 2018-04-01 of a share (or equity-fund unit) bought before
   2018-02-01, the cost is the higher of the actual cost and the lower of the 2018-01-31 close
   and the sale price (section 55(2)(ac)). It can cut a gain to nil but never makes a loss or
   turns one into a gain. The caller supplies the close as `Trade.close_2018_01_31`; a trade the
   rule applies to and has no close raises `CostsError`, never defaults to the actual cost. A
   short-term sale is not grandfathered, because the section is for gains under section 112A.
   The rule dates live in `config/costs.yaml` (`tax.grandfathering`).

## Consequences
- A backtest without costs *will be* impossible, but is not yet: `charges()` has no caller
  outside its own tests today. There is no fills ledger. The enforcement this ADR intends — every
  strategy calls `charges()` for every trade, and a test asserts the fills ledger carries non-zero
  statutory charges — is an acceptance criterion on P1-03 and P1-09, not something already in
  place. Until then, nothing in the repo stops a strategy from costing nothing.
- Raising or cutting a rate is a one-line YAML edit with an `effective_from` date; past backtests
  are not affected.
- A real Angel One contract note can be added as a sixth fixture row at any time with a one-line
  edit, no code change. It would also settle the two open questions: whether the ₹5 minimum truly
  applies to sell legs, and whether DP is ₹20 flat or ₹20 plus a separate CDSL component.
- Brokerage is a flat ₹20 a leg above ₹20,000 turnover, so the cost of a rebalance now scales with
  the number of orders, not just turnover. Small positions are disproportionately expensive: a
  ₹5,000 position costs ₹11.85 to buy, ₹11.10 to sell and ₹23.60 to settle — ₹46.55, **0.93% round
  trip** before slippage, against 0.27% on a ₹1.5 lakh position. (An earlier draft of this bullet
  said "around 0.5%"; that was wrong, and the figure matters because it feeds the rule.) Portfolio
  construction (P1-07) has to respect a minimum position size.
- **The earliest priceable date is 2005-09-20** (the exchange charge), using the assumed rates
  of ADR 0019. All three `must_include_periods` in `config/validation.yaml` can be priced.
  Pinned by `test_earliest_priceable_date_is_pinned`.
- The golden round trips are dated 2026-12-12, so they use NSE/FA/73061's split (exchange
  ₹306.99 + IPFT ₹0.01 per crore). The total is the same ₹307 as before; only the per-line
  expected values changed, and the calculator observations did not.
- If Angel One changes its rounding (e.g. starts rounding each line before summing GST), the fix
  is in one place.

## Alternatives considered
- Hard-code rates in Python: fastest, but every rate change means a code diff instead of a config
  diff, and old backtests silently re-compute with new rates.
- Use float for money: paisa drift within a few trades, visible in reconciliation. Rejected.
- Include DP charges in `charges()`: mixes per-order and per-day logic; a second sell of the same
  ISIN on one day would double-count. Settled separately.
- Keep ₹0 brokerage and add a margin of safety elsewhere: hides a known, exact cost behind a fudge
  factor and breaks contract-note reconciliation in Phase 3. Rejected.
- Make the code bug-compatible with the calculator's buy-leg-only ₹5 floor: contradicts Angel
  One's published pricing and would undercharge real sell orders below ₹5,000. Rejected.
- Model surcharge in `tax()`: needs the owner's slab income and other-capital-gain totals,
  which the system does not and should not know. Rejected.
- **The 2018 rule uses the close, the Act uses the day's highest price.** Section 55(2)(ac)'s
  Explanation takes "the highest price of the capital asset quoted" on 31 January 2018 (or the last
  earlier trading day). The owner chose the close on 2026-12-17. A close is never above that day's
  high, so the model's cost is never higher than the law's and tax is never understated, but it can
  be overstated: the most is the gap between the high and the close times 10%, on the shares that
  had a gain above their 2018-01-31 value. To use the high instead, pass the high in the same
  field; the code does not care which it is, only the field's name would then be wrong.
- The close is the share's last trading day on or before 2018-01-31 (the Act's own fallback when
  it did not trade that day), in the same price basis as the trade's buy and sell prices. A split
  or bonus after 2018-01-31 means all three adjusted, or none; the Act has separate cost rules for
  bonus shares, which are not modelled. The Act's other rule, for a share not yet listed on
  2018-01-31, cannot arise from an on-exchange purchase and is not modelled.
- Someone has to supply `close_2018_01_31` for each such trade, from the price store. Backtests
  that sell pre-2018 holdings after 2018-04-01 stop with a `CostsError` until they do. Nothing in
  the repo supplies it yet (P1-03).
- Not modelled, and the sources do not say whether it matters: section 112A needs STT paid on the
  purchase as well, with exceptions notified separately. An on-exchange delivery buy has paid it.
