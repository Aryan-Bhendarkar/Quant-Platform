# P0-06: Point-in-time index membership

- Phase: 0
- Status: in review (real-data check against NSE lists open: owner downloads, see Evidence)
- Depends on: P0-04
- protected: no
- Spec: docs/architecture/system-spec.md §12; CLAUDE.md rule 2

## Goal

Backtests use the stocks that were actually in Nifty 50 / Nifty 200 on each date.

## Acceptance criteria

- [x] `universe_membership(index, symbol, from_date, to_date)` built from NSE index change notices / historical constituent files (marketcalls reconstruction of NSE press releases, not NSE files directly; `reference/universe_membership.parquet`, `to_date` exclusive)
- [x] `qp.data.universe(index, date)` returns that date's members (raises outside coverage and for NIFTY_200)
- [x] Test: member count is 50 / 100 on 20 random dates (200 not possible: Nifty 200 is not in the dataset; documented extras excluded)

## Real-data check

- [ ] Membership on 3 dates matches NSE's published lists for those dates. **Not done:** no NSE list could be sourced without scraping. Owner downloads: `docs/owner-downloads.md` section E.

## Note (2026-12-09, ADR 0014)

Reduced scope: import the `marketcalls/india-index-pit-universe` lists (2015 onward, data only)
and NSE index press releases, and use them as the cross-check for P0-15's liquidity universe.
The backtest universe itself comes from P0-15.

## Evidence (2026-12-12)

- Dataset commit `10bd1e25f93327b8b2d5f199ffcdc23bfe4c9b97`; `qp data universe download` then `build`.
- Exactly 50 / 50 / 100 / 500 members on every day 2015-01-01 to 2026-12-02 (NIFTY_50, NEXT_50, 100,
  500), extras excluded. Table matches the dataset's 144 month-end lists per index.
- 20 random sessions: every Nifty 50 / 100 member has an `EQ` price row that day (0 missing).
- Leakage tests (`-m leakage`): five new; each fails when `from_date` is ignored or exits are dropped.
- Details and gaps: `docs/research/p0-06-membership-check-2026-12-12.md`.
