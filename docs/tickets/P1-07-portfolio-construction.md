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

## Review follow-up (2026-12-22)

Added defensive mode (signals exactly `kill_switch.safe_etf`), input checks (bad or stale prices,
non-finite estimates) and dust-trim tolerances.

Owner to confirm:

1. Defensive mode overrides the 30-day tax hold (and the no-trade band).
2. Defensive mode stays within the 25% turnover limit: stocks are sold first, so a full book takes
   four sessions to leave and four more to reach the safe ETF, in cash meanwhile.
3. `safe_etf` is exempt from the stock and sector caps, unknown-sector pool, minimum count,
   averaging-down, tax hold and volatility history. P1-08 must apply the same exemptions.

Known limitation (rule left as is, owner's decision): no averaging down. A book built over several
sessions can stall: a name that falls below its average cost before reaching its target weight is
not bought further, so the target may never be reached and the rest stays in cash.
