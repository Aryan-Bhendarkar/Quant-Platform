# P1-04: Trial ledger, MLflow, deflated Sharpe, CPCV

- Phase: 1
- Status: review
- Depends on: P1-03
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §13, §15

## Goal

Every attempt counts, so luck cannot pass as skill.

## Acceptance criteria

- [x] Every `qp validate` run appends to `docs/research/trial_ledger.csv` and logs an MLflow run (refused runs write neither)
- [x] Deflated Sharpe ratio (Bailey & López de Prado) using the ledger's trial count and return skew/kurtosis
- [ ] Combinatorial purged CV for strategies with fitted parameters; probability of backtest overfitting reported
      (half done: `qp.validation.cpcv` is built and leakage-tested and PBO is on the tear sheet, but no
      strategy has fitted parameters, so CPCV is not wired into the harness; one that declares
      `fitted_parameters` fails the gate)
- [x] Unit tests against worked examples from the papers (PSR and DSR numbers recalled from the
      papers and reproduced independently, not checked against a copy; CPCV split counts from
      López de Prado; PBO cases derived by hand)

## Real-data check

- [x] The DSR of the trend filter is shown on its tear sheet with the trial count.
      (2026-12-28: DSR 0.271 with 34 trials; needs 0.95.)
