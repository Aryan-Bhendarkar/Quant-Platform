# P0-04: Daily price ingestion to Parquet

- Phase: 0
- Status: in-progress
- Depends on: P0-02, P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §12

## Goal

20 years of daily OHLCV for NSE stocks and ETFs, updated each evening.

## Acceptance criteria

- [ ] Ingest NSE bhavcopy files (history + daily) and SmartAPI candles as a cross-check
- [x] Store in Parquet partitioned by year, schema `prices_daily` from the spec
- [x] Idempotent: re-running a day changes nothing
- [x] `uv run qp data update --date YYYY-MM-DD` and a catch-up step registered in `qp run daily`
- [x] Secrets read from environment only

## Real-data check

- [ ] Data for 2005-01-01 to today loads; NIFTYBEES close for 5 random dates matches the NSE website.

## Progress

- Done: parser for both bhavcopy layouts, `qp data import`, schema and rules in ADR 0012.
- Two real files imported (2005-01-03: 816 rows; 2026-12-07: 3763 rows); a second import changed
  nothing.
- Sources decided in ADR 0013: owner-downloaded bhavcopy for history (NSE's terms forbid
  automated collection), SmartAPI daily candles in a separate `prices_broker` store.
- Done: `qp data update --date` imports from `QP_DATA_DIR/inbox/`; the `market_data` daily step
  uses it and fails, naming the file to download, when it is missing. Real run: 2026-12-07
  "unchanged" (exit 0), 2026-12-08 "no bhavcopy" (exit 1).
- Done: SmartAPI client (login with TOTP, candles, logout, 40/min throttle), broker store,
  cross-check, `qp data broker`. Real scrip master: 2,826 NSE `-EQ` symbols, NIFTYBEES 10576.
- Open: a real SmartAPI login and cross-check (needs the owner's credentials); the symbol set for
  the daily SmartAPI step (time budget, ADR 0013); the history backfill.
- The old layout with ISIN and trade-count columns has not been tested with a real file.
