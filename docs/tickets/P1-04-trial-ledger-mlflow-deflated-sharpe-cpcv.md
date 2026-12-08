# P1-04: Trial ledger, MLflow, deflated Sharpe, CPCV

- Phase: 1
- Status: todo
- Depends on: P1-03
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §13, §15

## Goal

Every attempt counts, so luck cannot pass as skill.

## Acceptance criteria

- [ ] Every `qp validate` run appends to `docs/research/trial_ledger.csv` and logs an MLflow run
- [ ] Deflated Sharpe ratio (Bailey & López de Prado) using the ledger's trial count and return skew/kurtosis
- [ ] Combinatorial purged CV for strategies with fitted parameters; probability of backtest overfitting reported
- [ ] Unit tests against worked examples from the papers

## Real-data check

- [ ] The DSR of the trend filter is shown on its tear sheet with the trial count.
