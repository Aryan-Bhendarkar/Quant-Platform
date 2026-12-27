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
  trim_tolerance: 0.001    # weight: smaller partial sells skipped; drifted caps trimmed this far under
  vol_tolerance: 0.0025    # a held book over the vol target is trimmed this far under it
  max_price_stale_days: 10 # calendar days from the last session to the decision, and to the trade
  max_unpriced_share: 0.20 # unpriced share (delisted excluded); more: priced exits only
  vol_floor: 0.10          # annual; a calmer candidate is sized as if it had this volatility
```

Also for the owner to decide:

1. **Sector data.** There is none. Unknown-sector names count against every sector, so with no
   data the stock book is held to 30% of the portfolio. P1-07 needs point-in-time sectors (a new
   data source: ADR) before it can be used.
2. **Turnover definition.** Buys plus sells over portfolio value, at most 25%. Building from cash
   takes four rebalance days or more.
3. The builder reads `risk_limits.yaml` directly, without the 24-hour delay that
   `qp.risk.config.load()` is to enforce. Switch to it when P1-08 lands.

The tolerances are code constants (`TRIM_TOLERANCE`, `VOL_TOLERANCE`, `MAX_STALE_DAYS`,
`MAX_UNPRICED_SHARE`). They never
let a book exceed a limit: a skipped sell must leave every limit satisfied, and a drift trim goes
below the limit, not up to a looser one. A pro-rata sector or volatility trim can still make small
sells in each name; what the margin stops is their repeating every session.

`vol_floor` is the code constant `VOL_FLOOR`. It applies to sizing only, not to the measured
portfolio volatility. 10% is a judgement, set below the usual volatility of an NSE stock. How often
it binds, measured on 2026-12-27 (`liquid(200)` at each month end, 2005-07 to 2024-12, the EWMA
estimate the builder uses): 11 of 46,781 stock-months (0.024%). That is how often it acts, not what it does to results: the value is not
tuned or backtested. Without it a nearly flat price takes almost all the raw weight and the rest of
the book is sold.
