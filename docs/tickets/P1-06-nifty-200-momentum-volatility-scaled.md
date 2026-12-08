# P1-06: Nifty 200 momentum, volatility-scaled

- Phase: 1
- Status: todo
- Depends on: P1-03, P0-08
- protected: no
- Spec: docs/architecture/system-spec.md §4

## Goal

The main return sleeve.

## Acceptance criteria

- [ ] Rank by risk-adjusted 6/12-month return skipping the last month; top 25; monthly rebalance
- [ ] Defensive mode when the index trend filter is off
- [ ] Turnover and cost drag reported

## Real-data check

- [ ] `qp validate nifty200_momentum` runs; results compared with the replication from P0-08.
