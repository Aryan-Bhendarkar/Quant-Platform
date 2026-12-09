# P0-15: Liquidity universe and the SURVIVOR_ONLY stamp

- Phase: 0
- Status: todo
- Depends on: P0-11, P0-13
- protected: no
- Spec: ADR 0014 §6, §7

## Goal

A point-in-time universe that never needs today's index lists, and a hard stop on survivor-only backtests.

## Acceptance criteria

- [ ] `qp.data.universe.liquid(n=200, asof)`: top n by 6-month median traded value among EQ securities listed at `asof`, rebuilt monthly, stored with as_of
- [ ] Cross-check against official Nifty 200 membership from `marketcalls/india-index-pit-universe` (2015 onward) and NSE press releases: overlap reported per year
- [ ] Every dataset and backtest carries `coverage = full | survivor_only`; the backtest gate refuses `survivor_only` (proposal for the protected validation code if needed)
- [ ] P0-06 is reduced to importing the marketcalls lists and press releases for this cross-check

## Real-data check

- [ ] Universe overlap with official Nifty 200 is reported for 2015–2026, and a survivor-only backtest is refused with a clear message.
