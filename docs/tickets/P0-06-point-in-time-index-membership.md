# P0-06: Point-in-time index membership

- Phase: 0
- Status: todo
- Depends on: P0-04
- protected: no
- Spec: docs/architecture/system-spec.md §12; CLAUDE.md rule 2

## Goal

Backtests use the stocks that were actually in Nifty 50 / Nifty 200 on each date.

## Acceptance criteria

- [ ] `universe_membership(index, symbol, from_date, to_date)` built from NSE index change notices / historical constituent files
- [ ] `qp.data.universe(index, date)` returns that date's members
- [ ] Test: member count is 50 / 200 on 20 random dates (allowing for documented transition days)

## Real-data check

- [ ] Membership on 3 dates matches NSE's published lists for those dates.

## Note (2026-12-09, ADR 0014)

Reduced scope: import the `marketcalls/india-index-pit-universe` lists (2015 onward, data only)
and NSE index press releases, and use them as the cross-check for P0-15's liquidity universe.
The backtest universe itself comes from P0-15.
