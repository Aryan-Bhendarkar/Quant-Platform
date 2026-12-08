# P1-09: OMS and OpenAlgo adapter (paper mode)

- Phase: 1
- Status: todo
- Depends on: P1-08
- protected: no
- Spec: docs/architecture/system-spec.md §3, §6; ADR 0003

## Goal

Orders flow through one path; for now only to the paper adapter.

## Acceptance criteria

- [ ] Idempotent client order IDs; retries cannot double-send
- [ ] Limit orders within the price band; algo tag field carried on every order
- [ ] Adapters: `PaperAdapter` (next-open fills with slippage + `costs.charges`; disaster stop triggers on the day's low, fills at the stop or at the open on a gap) and `OpenAlgoAdapter` (disabled unless mode is live)
- [ ] Implementation shortfall (decision close vs fill price) recorded for every order
- [ ] End-of-day reconciliation of ledger vs adapter positions

## Real-data check

- [ ] A simulated month of rebalances reconciles to the rupee.
