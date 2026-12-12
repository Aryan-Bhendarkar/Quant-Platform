# ADR 0015: One cost and tax function for every trade, dated rates, Angel One contract-note parity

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
   classifies each trade by holding period (`> 365` days = long term), and picks the STCG/LTCG
   **rate per trade** using `sell_date`. This handles the Finance Act 2024 mid-FY transition
   (2024-07-23): pre-cutoff FY 2024-25 sells pay STCG 15% / LTCG 10%; post-cutoff pay STCG 20% /
   LTCG 12.5%. The FY-wide LTCG exemption uses the FY-end block (₹1.25L for FY 2024-25 and
   later; ₹1L before) and is applied to the highest-rate regime first — both choices are the
   taxpayer-favourable reading of the Section 112A proviso added by Finance Act 2024.
7. **No surcharge or cess in `tax()`.** Surcharge and cess depend on the owner's total income and
   are computed outside the strategy. The function returns the base CGT only; the daily report
   can add the owner's slab-dependent surcharge separately.

## Consequences
- A backtest without costs is impossible: every strategy calls `charges()` for every trade; a
  test asserts that the fills ledger has non-zero statutory charges.
- Raising or cutting a rate is a one-line YAML edit with an `effective_from` date; past backtests
  are not affected.
- A real Angel One contract note can be added as a sixth fixture row at any time with a one-line
  edit, no code change. It would also settle the two open questions: whether the ₹5 minimum truly
  applies to sell legs, and whether DP is ₹20 flat or ₹20 plus a separate CDSL component.
- Brokerage is a flat ₹20 a leg above ₹20,000 turnover, so the cost of a rebalance now scales with
  the number of orders, not just turnover. Small positions are disproportionately expensive: a
  ₹5,000 order pays ₹5 brokerage plus ₹20 DP on exit, around 0.5% round trip. Portfolio
  construction (P1-07) has to respect a minimum position size.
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
