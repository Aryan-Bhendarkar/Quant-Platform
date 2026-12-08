# P1-07: Portfolio construction

- Phase: 1
- Status: todo
- Depends on: P1-06
- protected: no
- Spec: docs/architecture/system-spec.md §5

## Goal

Turn sleeve signals into target weights the risk engine will accept.

## Acceptance criteria

- [ ] Volatility targeting to 15% annual (EWMA covariance)
- [ ] Caps: 10% per stock, 30% per sector, min 15 holdings in the momentum sleeve
- [ ] Turnover limit; no-trade band: skip a trade if its expected gain is smaller than its round-trip cost
- [ ] Tax-aware hold: a borderline position within 30 days of 12 months is kept for LTCG unless a hard exit rule fires
- [ ] Disaster stop (3 × ATR(20), clamped 12–25%) applied in the backtest exactly as it will be at the broker
- [ ] Property tests: weights sum to <= 1, every cap holds

## Real-data check

- [ ] Target weights for every rebalance since 2005 pass all caps.
