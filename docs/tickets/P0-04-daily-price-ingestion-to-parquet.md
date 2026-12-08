# P0-04: Daily price ingestion to Parquet

- Phase: 0
- Status: todo
- Depends on: P0-02, P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §12

## Goal

20 years of daily OHLCV for NSE stocks and ETFs, updated each evening.

## Acceptance criteria

- [ ] Ingest NSE bhavcopy files (history + daily) and SmartAPI candles as a cross-check
- [ ] Store in Parquet partitioned by year, schema `prices_daily` from the spec
- [ ] Idempotent: re-running a day changes nothing
- [ ] `uv run qp data update --date YYYY-MM-DD` and a catch-up step registered in `qp run daily`
- [ ] Secrets read from environment only

## Real-data check

- [ ] Data for 2005-01-01 to today loads; NIFTYBEES close for 5 random dates matches the NSE website.
