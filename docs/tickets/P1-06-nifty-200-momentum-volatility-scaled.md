# P1-06: Nifty 200 momentum, volatility-scaled

- Phase: 1
- Status: partial (strategy code on synthetic data; no universe data, backtest or cost drag)
- Depends on: P1-03, P0-08
- protected: no
- Spec: docs/architecture/system-spec.md §4

## Goal

The main return sleeve.

## Acceptance criteria

- [ ] Rank by risk-adjusted 6/12-month return skipping the last month; top 25; monthly rebalance. PARTIAL: ranking and top N are done and tested on synthetic prices (`qp.strategies.nifty200_momentum`). "monthly" is only declared (`rebalance`, from the config): no caller schedules it yet.
- [x] Defensive mode when the index trend filter is off (synthetic tests)
- [ ] Turnover and cost drag reported. PARTIAL: `turnover()` computes weights bought and sold from two books; nothing reports it yet and cost drag is not computed (needs order values from a backtest, P1-03, through `qp.validation.costs`).

## Real-data check

- [ ] `qp validate nifty200_momentum` runs; results compared with the replication from P0-08. NOT run: `qp validate` is P1-03, P0-08 is not done.

## Notes (2026-12-22)

- Built: the strategy, `turnover()`, synthetic-data and leakage tests. No backtest, no performance numbers, not run on real data.
- Open dependencies: P1-03 (harness) and P0-08 (replication).
- Universe: passed in by the caller and must be point-in-time. Nifty 200 membership is NOT held. `qp.data.liquidity_universe.liquid(200, ...)` is a substitute, not the index, and carries its own `coverage` stamp.
- Choices to confirm: score = mean of cross-sectional z-scores of `ret_<6,12>m_skip1 / vol_60d` (NSE uses one-year volatility; the store has none). Defensive mode = one row for `LIQUIDBEES`. Unknown trend, or fewer than `top_n` eligible names = no rows (keep holdings).
- Choices to confirm: no view when eligible names are under `MIN_ELIGIBLE_SHARE` = 0.8 of the universe given (ETFs not counted). Measured 2026-12-26, read-only, on `qp-data/features`: `liquid(200)` at each month end, eligibility as the strategy computes it, 234 month starts 2005-08 to 2025-01. Lowest non-zero share 0.82 (2006-02); from 2008 lowest non-zero 0.925. 8 months had none eligible: 2005-08 to 2006-01 (12-month warm-up), 2020-02 and 2020-03 (`NIFTYBEES` features absent, so no session to rank).
- Choices to confirm: a negative return divided by volatility rewards HIGH volatility (of two losers, the more volatile scores higher). Not changed.
