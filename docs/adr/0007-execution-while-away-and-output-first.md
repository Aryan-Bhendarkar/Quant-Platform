# ADR 0007: Execution while the laptop is off, and output-first design

- Status: accepted
- Date: 2026-12-08

## Context
The owner uses the laptop roughly 10:30–22:30 with breaks, and it is often off or asleep during
market hours (09:15–15:30 IST). Results (returns after costs and tax, and small drawdowns) matter
most; the research paper is a bonus. ADR 0006 already moves decisions to the evening.

## Decision

### Trading without the laptop
1. **Orders are placed the evening before.** The evening run sends the next session's orders as
   after-market orders (AMO). The broker holds them and sends them to the exchange at the open.
   The laptop does not need to be on at 09:15.
2. **Protection lives at the broker.** Every live position carries a broker-side GTT stop
   (good till triggered) for delivery holdings. It is a *disaster stop*, not a trading signal:
   3 × ATR(20) below the entry-adjusted price, clamped to 12–25%. The evening run re-syncs all
   stops daily (new positions, exits, corporate actions, which can cancel GTTs).
3. **The same stop exists in backtests and paper.** The paper engine triggers it when the day's low
   crosses the stop and fills at the stop price, or at the open if the stock gaps below it. A rule
   that exists only in live trading would make backtests lie.
4. **Watching the market is optional.** When the laptop happens to be on during market hours, an
   optional `qp watch` mode polls positions every 5 minutes at low priority and alerts on large
   moves. Strategy decisions never depend on it.
5. **Static IP for live orders (Phase 3).** Orders must come from a whitelisted static IP. The
   default plan keeps everything on the laptop and routes only broker API traffic through a small
   static-IP VPS used as a private exit node (WireGuard or Tailscale). Confirm with the broker that
   this setup is accepted before going live; otherwise move the evening run to that VPS.

### Output first
What moves net returns, in order, and how the system acts on each:

| Lever | Design choice |
| --- | --- |
| Signal quality | Few robust, evidence-backed sleeves; regime gate; meta-model only if it beats them after costs |
| Risk sizing | Volatility targeting, caps, drawdown ladder, disaster stops |
| Costs | No-trade band: skip a trade if its expected gain is smaller than its cost; monthly, not daily, rebalancing |
| Tax | Tax-aware exits: a borderline holding within 30 days of its 12-month mark is held for LTCG (12.5%) instead of STCG (20%), unless it breaks a hard exit rule |
| Execution | Next-open limit orders with a price band; implementation shortfall (decision close vs fill) tracked per order |
| Honesty | Deflated Sharpe, locked holdout, paper vs backtest drift; a strategy that fails is cut fast |

App speed serves research throughput: features are computed once into a wide Parquet matrix;
backtests are vectorized (Polars, vectorbt, Numba); parameter studies run in parallel only when the
owner starts them; the daily run targets under 2 minutes; the dashboard reads small precomputed
tables so every screen opens in under 1 second.

## Consequences
- Live phase needs DDPI/POA (or broker authorisation) so GTT sell orders can execute from holdings.
- GTT is not a guarantee (gaps, broker cancellations); the stop sync and the next evening's
  reconciliation catch failures.
- The tax-aware rule and the disaster stop must be in every backtest from P1-07 onward.

## Alternatives considered
- Always-on intraday monitoring on the laptop: impossible with the owner's schedule, and not needed
  for daily strategies.
- No stops at all: one bad gap day can do outsized damage while the laptop is off.
- Tight trading stops: they cut momentum winners early and add costs.
