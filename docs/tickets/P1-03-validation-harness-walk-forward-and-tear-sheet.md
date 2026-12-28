# P1-03: Validation harness: walk-forward and tear sheet

- Phase: 1
- Status: review
- Depends on: P0-03, P1-02, **P0-16** (cost-table backfill)
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §15; config/validation.yaml

## Goal

One command decides whether a strategy may move on.

## Prerequisite: what the cost table covers

`qp.validation.costs.charges()` prices from **2005-09-20** (not 2005-01-03) (P0-16, ADR 0019); some periods use
assumed rates. `tax()` prices a sale from 2005-01-03 (P0-21). A long-term sale on or after
2018-04-01 of a share bought before 2018-02-01 needs that share's 2018-01-31 close in
`Trade.close_2018_01_31`, or `tax()` raises (ADR 0015, item 9); the harness must supply it. Tax on
a non-equity fund (LIQUIDBEES) is not modelled.

## Acceptance criteria

- [x] `uv run qp validate <strategy>`: walk-forward backtest with costs and tax, benchmark Nifty 50 TRI
- [x] The cost total includes **slippage** from `config/validation.yaml`'s `costs.slippage_per_side`.
      `qp.validation.costs` does not model it (ADR 0015 §7) and at 30 bps a round trip it is larger
      than every statutory charge combined, so a tear sheet without it is roughly half the real
      cost. A test must assert the tear sheet's cost total exceeds the sum of `charges()` +
      `settlement_charges()` by the slippage term
- [x] A test asserts the fills ledger carries non-zero statutory charges on every fill, so a
      strategy cannot silently backtest for free (the enforcement ADR 0015 promises but does not
      yet have: `charges()` has no caller outside its own tests today)
- [x] After-tax return uses `TaxResult.total_tax_with_cess`, not `total_tax`, and the tear sheet
      lists `TaxResult.assumed` (P0-23)
- [x] Parameter perturbation ±20% run automatically
- [x] Tear sheet (HTML + JSON) with every backtest-gate rule marked pass/fail
- [x] Exit code 0 only if every gate passes

- [x] The tear sheet lists every assumed line a result used (`Charges.assumed`,
      `SettlementCharges.assumed`, ADR 0019) with its share of total cost. A gate period priced
      mostly from assumed rates is reported as such, and does not read as a plain pass.
- [x] A gate that passes on data before 2019-10-01 is re-run at 0.50% brokerage a side, and both
      results are shown.

## Notes from the build (2026-12-28)

- Walk-forward: no strategy has fitted parameters, so it is one point-in-time run reported as
  calendar-year folds.
- The deflated Sharpe gate fails until P1-04 supplies the trial count, so no run exits 0 yet.
- Spec §15 "costs 0.3%/side" (`costs.conservative_total_per_side`): each fill is topped up to it.
- The one-ETF sleeve is sized by `qp.decision.sleeve` (construct cannot express it), under the
  same 25% daily turnover limit.
- Not modelled: dividends, the 2% limit band, interest on cash, tax on non-equity funds (a
  realised gain there fails `tax_complete`).

## Real-data check

- [ ] Index trend filter produces a complete tear sheet; the owner reads every number.
