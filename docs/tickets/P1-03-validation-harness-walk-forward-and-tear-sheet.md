# P1-03: Validation harness: walk-forward and tear sheet

- Phase: 1
- Status: todo
- Depends on: P0-03, P1-02, **P0-16** (cost-table backfill)
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §15; config/validation.yaml

## Goal

One command decides whether a strategy may move on.

## Prerequisite: the cost table must reach back over the gate window

`qp.validation.costs.charges()` raises `CostsError` for any date before **2023-07-01** (the
earliest `exchange_fee` block; ADR 0015 Consequences). The walk-forward in this ticket runs over
`config/validation.yaml`'s `min_history_years: 12` and its three `must_include_periods`
(2008-09, 2020, 2022), every one of which is in that gap, so the harness will raise on its first
pre-2023 trade. **Do not work around it** by skipping those sessions, defaulting a rate or
catching the error — that would hand back a tear sheet computed on partial costs. Finish ticket
**P0-16** (backfill the dated table from circulars) first, or stop and tell the owner.

## Acceptance criteria

- [ ] `uv run qp validate <strategy>`: walk-forward backtest with costs and tax, benchmark Nifty 50 TRI
- [ ] The cost total includes **slippage** from `config/validation.yaml`'s `costs.slippage_per_side`.
      `qp.validation.costs` does not model it (ADR 0015 §7) and at 30 bps a round trip it is larger
      than every statutory charge combined, so a tear sheet without it is roughly half the real
      cost. A test must assert the tear sheet's cost total exceeds the sum of `charges()` +
      `settlement_charges()` by the slippage term
- [ ] A test asserts the fills ledger carries non-zero statutory charges on every fill, so a
      strategy cannot silently backtest for free (the enforcement ADR 0015 promises but does not
      yet have: `charges()` has no caller outside its own tests today)
- [ ] Parameter perturbation ±20% run automatically
- [ ] Tear sheet (HTML + JSON) with every backtest-gate rule marked pass/fail
- [ ] Exit code 0 only if every gate passes

## Real-data check

- [ ] Index trend filter produces a complete tear sheet; the owner reads every number.
