# P1-07: Portfolio construction

- Phase: 1
- Status: code done except the backtest wiring; real-data check open
- Depends on: P1-06
- protected: no
- Spec: docs/architecture/system-spec.md §5

## Goal

Turn sleeve signals into target weights the risk engine will accept.

## Acceptance criteria

- [x] Volatility targeting to 15% annual (EWMA covariance)
- [x] Caps: 10% per stock, 30% per sector, min 15 holdings in the momentum sleeve
- [x] Turnover limit; no-trade band: skip a trade if its expected gain is smaller than its round-trip cost
- [x] Tax-aware hold: a borderline position within 30 days of 12 months is kept for LTCG unless a hard exit rule fires
- [ ] Disaster stop (3 × ATR(20), clamped 12–25%) applied in the backtest exactly as it will be at the broker
- [x] Property tests: weights sum to <= 1, every cap holds

## Real-data check

- [ ] Target weights for every rebalance since 2005 pass all caps.

## Result (2026-12-22)

`qp.decision.portfolio.construct()` and `qp.decision.stops`.

- Disaster stop: pure functions only (ATR, stop price, simulated fill). Unticked: no backtest
  calls them yet (P1-03).
- No-trade band: the gain-against-cost rule works when the caller passes an expected gain. No
  signal provides one yet; until then only resizes under 0.5% of the portfolio are skipped.
- Real-data check: not run. It needs the momentum signals (P1-06) and point-in-time sectors,
  which no dataset holds. Without sectors the stock book is held to 30% of the portfolio.
- Not built: combining this sleeve with the index trend ETF sleeve.
