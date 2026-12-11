# ADR 0015: One cost and tax function for every trade, dated rates, Angel One contract-note parity

- Status: accepted
- Date: 2026-12-11
- Evidence: Angel One brokerage calculator (angelone.in/brokerage-calculator), NSE circulars on
  transaction charges, SEBI turnover-fee notifications, Finance Act 2024 (STCG/LTCG), Indian
  Stamp Act 2020 uniform duty (effective 2020-07-01).

## Context
A backtest, paper fill and live fill must all compute charges the same way, or realised P&L will
drift from the broker's contract note. Costs change (SEBI cuts the exchange fee, the stamp duty
is unified, the Finance Act raises CGT rates); old backtests must keep using the rates that were
in force at the time, otherwise a historical signal looks cheaper or more expensive than it was.

The owner trades on NSE cash equity delivery through Angel One, which currently charges zero
brokerage on delivery (iTrade Prime, since 2023). Statutory charges still apply: STT, stamp duty,
exchange transaction charge, SEBI turnover fee, and GST on the broker-controlled components.

## Decision
1. **One function, one source of truth.** `qp.validation.costs.charges(side, qty, price, segment,
   on_date)` returns the breakdown and total. Backtests, paper and live all import it.
2. **Dated rate table in `config/costs.yaml`.** Every rate carries an `effective_from` date. The
   function picks the block whose `effective_from <= on_date`. Missing coverage raises
   `CostsError` (never a silent default). Initial coverage: the current regime (brokerage from
   2023-01-01; STT since 2013-06-01; exchange fee split at 2024-10-01; stamp duty from
   2020-07-01; GST at 18% since 2017-07-01; SEBI turnover fee at ₹10/crore throughout).
3. **Decimal money, paisa rounding.** All math uses `decimal.Decimal`. Each returned line is
   rounded to 2 dp with `ROUND_HALF_UP`. GST is computed on the unrounded sum of its base
   components, then rounded. The returned `total` equals the sum of the rounded lines (the
   convention Angel One's calculator uses, verified to the paisa against three worked examples).
4. **Only allowed segment is `NSE_EQ_DELIVERY`.** The function rejects anything else with a
   `CostsError`, matching risk rule 9 (no F&O, no intraday). Extra segments are added by a
   future ADR if the owner widens the mandate.
5. **DP charges are not per-order.** They are per-ISIN-per-sell-day and belong in the daily
   settlement step, not in `charges()`. They are logged separately in `fills_ledger`.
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
- A real Angel One contract note can be added as a fourth fixture row at any time with a one-line
  edit, no code change.
- If Angel One changes its rounding (e.g. starts rounding each line before summing GST), the fix
  is in one place.

## Alternatives considered
- Hard-code rates in Python: fastest, but every rate change means a code diff instead of a config
  diff, and old backtests silently re-compute with new rates.
- Use float for money: paisa drift within a few trades, visible in reconciliation. Rejected.
- Include DP charges in `charges()`: mixes per-order and per-day logic; a long/short-ISIN trade
  in one day would double-count. Settled separately.
- Model surcharge and cess in `tax()`: needs the owner's slab income and other-capital-gain
  totals, which the system does not and should not know. Rejected.
