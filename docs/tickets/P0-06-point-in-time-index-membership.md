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
