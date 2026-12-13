# P0-13: Verification against official files and NSE MCP

- Phase: 0
- Status: review (partial: waits on the owner's downloads)
- Depends on: P0-12, P0-14
- protected: no
- Spec: ADR 0014 §2, §3

## Goal

Prove the imported history equals NSE's own files before any backtest uses it.

## Acceptance criteria

- [x] `qp data verify-plan` writes `docs/owner-downloads-verification.md`: 60 dates (2–3 per year plus split/demerger/bank-merger dates) for the owner to download by hand
- [ ] `qp data verify` compares every EQ row on those dates (raw close, open, high, low, volume) with the imported history; tolerance ₹0.01 and 1 share
- [x] Also compares 50 random symbol-months after 2021-12-09 with NSE MCP `get_stock_history` (series `EQ` only)
- [ ] Delisted check: SATYAMCOMP, RANBAXY, HDFC (Ltd), ANDHRABANK, SYNDIBANK, ORIENTBANK present to their last trading day
- [ ] Writes `docs/research/verification-report.md` and a `verified` flag per source-year; unverified years cannot feed a backtest

## Real-data check

- [ ] Report shows zero mismatches for every year, or lists the years replaced by manual official files.

## Notes (2026-12-13)

- Criterion 1: the list has 69 dates, not 60: one random session per half-year, 45 in all, the last session of each of
  the six delisted symbols, 6 split, demerger and merger ex-dates (3, 2, 1: only one merger ex-date had its symbol stored on that session; bank mergers are covered by the delisted last days), 8 special weekend sessions and
  top-ups for the three must-include periods. Seed 20261213.
- Criterion 2 (not done on real data): the command is built and unit-tested (31 tests), but it has only compared the 2 official files the store was built from, never an owner download. On real data it compared the 2 official files held
  (2005-01-03: 751 EQ rows, 2026-12-07: 2,803 EQ rows), zero differences. The 69 downloads
  are not done, so no third-party year is verified yet.
- Criterion 3: 50 symbol-months, 10 per year 2022 to 2026, 1,022 rows matched, 0 price or volume
  differences; 5 stored rows on special weekend sessions are absent from NSE MCP (see the note).
- Not done (delisted): the six symbols are stored without a gap to 2013-07-03, 2015-04-01,
  2023-07-12, 2020-03-19, 2020-03-19 and 2020-03-20, but no file on disk states their last trading
  day, and NSE MCP returns nothing for HDFC. The planned downloads include each last stored day.
- Not done (flags): the report and a flag per source-year are written
  (`checks/verification/verified.json`, `qp.data.verify.require_verified`), but no backtest loader
  exists yet to call it, so "cannot feed a backtest" is not enforced.
- Not done (real-data check): 2 of 24 source-years verified (the two official `nse_manual` days).
- Evidence: `docs/research/p0-13-verification-2026-12-13.md`.
