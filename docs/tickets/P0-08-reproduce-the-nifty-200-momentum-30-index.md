# P0-08: Reproduce the Nifty 200 Momentum 30 index

- Phase: 0
- Status: todo
- Depends on: P0-03, P0-05, P0-06
- protected: no
- Spec: docs/architecture/system-spec.md §4, §16

## Goal

Prove the data and cost pipeline by rebuilding a published index before building our own strategy.

## Acceptance criteria

- [ ] Implement the published NSE methodology in `research/` (notebook + small module)
- [ ] Compare to the official TRI series: CAGR and yearly returns
- [ ] Write `docs/research/n200m30-replication.md` with the gap and its likely causes

## Real-data check

- [ ] CAGR within a few percentage points of the official index over the same dates.
