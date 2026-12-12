# ADR 0015: One cost and tax function for every trade, dated rates, Angel One calculator parity

> Parity is against Angel One's **brokerage calculator**, verified 2026-12-12. Contract-note parity
> is still outstanding: no contract note has been reconciled, so the title claim is calculator-level
> only. See Consequences.

- Status: accepted
- Date: 2026-12-11 (rates corrected 2026-12-12 after calculator verification)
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
   on_date)` returns the breakdown and total. Backtests, paper and live all import it.
2. **Dated rate table in `config/costs.yaml`.** Every rate carries an `effective_from` date. The
   function picks the block whose `effective_from <= on_date`. Missing coverage raises
   `CostsError` (never a silent default). Coverage: brokerage `min(₹20, 0.1% × turnover)` floored
   at ₹5 per order, from 2019-10-01; STT 0.1% both sides since 2013-06-01; stamp duty 0.015% on
   buy from 2020-07-01; exchange fee split at 2024-10-01 (0.00325% → 0.00297%); SEBI turnover fee
   0.0001% both sides; IPFT levy 0.0001% both sides; GST 18% since 2017-07-01; DP charge ₹20 per
   selling ISIN per day.
   Each block records whether it is calculator-verified or circular-only. The calculator takes no
   date, so only the regime in force on 2026-12-12 is verified; the 2023-07-01 exchange fee and
   every pre-2020 rate are unverified.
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
   later; ₹1L before) and is applied to the highest-rate regime first — both choices are the
   taxpayer-favourable reading of the Section 112A proviso added by Finance Act 2024, and the only
   two places this model leans optimistic (worth at most the exemption times the rate gap, about
   ₹3,125 in an FY).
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
   lists this and the other exclusions (demat AMC, CGT surcharge and cess, charges as a deduction
   from gains, loss set-off and carry-forward).
8. **No surcharge or cess in `tax()`.** Surcharge and cess depend on the owner's total income and
   are computed outside the strategy. The function returns the base CGT only; the daily report
   can add the owner's slab-dependent surcharge separately.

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
- **The earliest priceable date is 2023-07-01.** `charges()` raises `CostsError` for every date
  before it, because the `exchange_fee` table's earliest block starts there — that one component
  is the binding constraint (the others reach further back: stamp duty 2020-07-01, brokerage and
  the DP charge 2019-10-01, GST 2017-07-01, STT 2013-06-01, SEBI and IPFT fees 2013-04-01).
  P0-12 gives roughly 22 years of prices against 3.4 years of cost coverage, and all three
  `must_include_periods` in `config/validation.yaml` (2008-09, 2020, 2022) fall in the gap, so a
  **backtest over the gate window of system spec §15 is impossible until the table is
  backfilled**: P1-03's walk-forward will raise on its first pre-2023-07-01 trade.
  That 2023-07-01 edge is itself an artefact of this repo, not a fact about NSE's fee history: the
  ₹325-per-crore rate is right for the era, but **no circular is cited for the start date**, and
  0.00325% long predates 2023. Sourced coverage effectively begins at the calculator-verified
  2024-10-01 block, so the gap is if anything understated. It is the first item on P0-16's
  download list. Failing loud is
  the intended behaviour — a guessed historical rate silently misprices a backtest, which is worse
  than a refusal — but the gap is a real blocker, tracked as ticket P0-16 and pinned by
  `test_earliest_priceable_date_is_pinned`.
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
- Model surcharge and cess in `tax()`: needs the owner's slab income and other-capital-gain
  totals, which the system does not and should not know. Rejected.
