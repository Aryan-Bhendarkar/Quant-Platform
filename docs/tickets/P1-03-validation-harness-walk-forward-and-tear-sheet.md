# P1-03: Validation harness: walk-forward and tear sheet

- Phase: 1
- Status: todo
- Depends on: P0-03, P1-02
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §15; config/validation.yaml

## Goal

One command decides whether a strategy may move on.

## Acceptance criteria

- [ ] `uv run qp validate <strategy>`: walk-forward backtest with costs and tax, benchmark Nifty 50 TRI
- [ ] Parameter perturbation ±20% run automatically
- [ ] Tear sheet (HTML + JSON) with every backtest-gate rule marked pass/fail
- [ ] Exit code 0 only if every gate passes

## Real-data check

- [ ] Index trend filter produces a complete tear sheet; the owner reads every number.
