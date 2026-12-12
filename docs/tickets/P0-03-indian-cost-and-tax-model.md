# P0-03: Indian cost and tax model

- Phase: 0
- Status: in review (PR #9)
- Depends on: P0-01
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §6, §15; config/validation.yaml

## Goal

Every backtest, paper fill and live fill uses one charges function that matches a real contract note.

## Acceptance criteria

- [x] `qp.validation.costs.charges(side, qty, price, segment, on_date)` returns brokerage, STT, stamp duty, exchange fee, SEBI fee, IPFT fee, GST, total. The DP charge is per selling ISIN per day, so it is returned by `settlement_charges(sell_isins, on_date)` (ADR 0015 §5)
- [x] Delivery STT 0.1% on buy and sell; stamp duty on buy only; GST on brokerage + exchange + SEBI + IPFT fees (and on the DP charge, in `settlement_charges`)
- [x] Rates live in a dated table (`config/costs.yaml`), every block with `effective_from` and its verification status; missing coverage raises `CostsError`
- [x] `qp.validation.costs.tax(trades)` applies STCG 20% (<=12 months) and LTCG 12.5% above ₹1.25 lakh per FY, rate picked per trade by `sell_date`
- [x] Hypothesis property tests: charges >= 0, monotonic in quantity, round trip > 0, every line quantised to paisa
- [x] Golden test against **5** round trips read off Angel One's brokerage calculator on 2026-12-12 (`tests/fixtures/angel_one_charges.json`); derivation in `docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`

## Real-data check

- [x] Matches Angel One's brokerage calculator to within ₹0.05 per order. Worst residual on the
  five round trips is ₹0.02, from the calculator computing in JavaScript doubles (half-paisa ties
  round by bit pattern). Two caveats, both recorded in the fixture and ADR 0015 §3:
  - The calculator applies the ₹5 brokerage floor to the buy leg only. We encode Angel One's
    published policy (both legs), so the model is higher by a known amount on two of the five
    rows; the fixture stores that gap per row and the test reconciles through it.
  - Still open for the owner: a real contract note would settle the ₹5 sell-leg floor and whether
    DP is ₹20 flat or ₹20 plus a separate CDSL component.
