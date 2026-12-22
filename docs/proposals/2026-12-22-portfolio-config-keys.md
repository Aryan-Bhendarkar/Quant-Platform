# Portfolio construction settings not in config (P1-07)

`qp.decision.portfolio` reads caps, vol target, turnover limit and tax-hold days from
`config/risk_limits.yaml`. Four settings it needs are not there; they are code defaults today.

Proposed `portfolio` keys (owner edit):

```yaml
portfolio:
  ewma_lambda: 0.97        # daily covariance decay (RiskMetrics monthly-horizon value)
  cov_window_days: 252
  min_observations: 60     # fewer returns: no new buy
  min_resize_weight: 0.005 # no-trade band for resizes without an expected-gain estimate
```

Also for the owner to decide:

1. **Sector data.** There is none. Unknown-sector names count against every sector, so with no
   data the stock book is held to 30% of the portfolio. P1-07 needs point-in-time sectors (a new
   data source: ADR) before it can be used.
2. **Turnover definition.** Buys plus sells over portfolio value, at most 25%. Building from cash
   takes four rebalance days or more.
3. The builder reads `risk_limits.yaml` directly, without the 24-hour delay that
   `qp.risk.config.load()` is to enforce. Switch to it when P1-08 lands.
