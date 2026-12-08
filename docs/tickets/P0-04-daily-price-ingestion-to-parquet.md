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
- [ ] `uv run qp data update --date YYYY-MM-DD` and a catch-up step registered in `qp run daily`
- [ ] Secrets read from environment only

## Real-data check

- [ ] Data for 2005-01-01 to today loads; NIFTYBEES close for 5 random dates matches the NSE website.

## Progress

- Done: parser for both bhavcopy layouts, `qp data import`, schema and rules in ADR 0012.
- Two real files imported (2005-01-03: 816 rows; 2026-12-07: 3763 rows); a second import changed
  nothing.
- Open: where history and daily files come from. NSE's terms reportedly forbid automated
  collection; broker APIs are unlikely to cover delisted stocks.
- The old layout with ISIN and trade-count columns has not been tested with a real file.
