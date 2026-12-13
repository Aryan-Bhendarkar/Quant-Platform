# P0-04: Daily price ingestion to Parquet

- Phase: 0
- Status: review
- Depends on: P0-02, P0-09
- protected: no
- Spec: docs/architecture/system-spec.md §12

## Goal

20 years of daily OHLCV for NSE stocks and ETFs, updated each evening.

## Acceptance criteria

- [x] Ingest NSE bhavcopy files (history + daily) and SmartAPI candles as a cross-check
  (parser for both layouts and the inbox import are done; loading the full history moved to
  P0-12/P0-13 under ADR 0014)
- [x] Store in Parquet partitioned by year, schema `prices_daily` from the spec
- [x] Idempotent: re-running a day changes nothing
- [x] `uv run qp data update --date YYYY-MM-DD` and a catch-up step registered in `qp run daily`
- [x] Secrets read from environment only

## Real-data check

- [x] NIFTYBEES close for 5 dates matches NSE: 2026-12-01 to 2026-12-07, open, high, low, close and
  volume equal NSE's bhavcopy MCP server exactly; the 2026-12-07 bhavcopy row too
  (`docs/research/p0-04-verification-2026-12-09.md`).
- [ ] Data for 2005-01-01 to today loads: moved to P0-13 (ADR 0014).

## Progress

- Done: parser for both bhavcopy layouts, `qp data import`, schema and rules in ADR 0012.
- Two real files imported (2005-01-03: 816 rows; 2026-12-07: 3763 rows); a second import changed
  nothing.
- Sources decided in ADR 0013: owner-downloaded bhavcopy for history, SmartAPI daily candles in a
  separate `prices_broker` store. (ADR 0017 now allows low-rate automated NSE requests for small
  files, but bulk bhavcopy history stays off NSE — ADR 0014's third-party route.)
- Done: `qp data update --date` imports from `QP_DATA_DIR/inbox/`; the `market_data` daily step
  uses it and fails, naming the file to download, when it is missing. Real run: 2026-12-07
  "unchanged" (exit 0), 2026-12-08 "no bhavcopy" (exit 1).
- Done: SmartAPI client (login with TOTP, candles, logout, requests 1.8 s apart, retries on
  403/429), broker store, cross-check, `qp data broker`. Real scrip master: 2,826 NSE `-EQ`
  symbols, NIFTYBEES 10576.
- Done: `market_data` falls back to SmartAPI (ETFs + top 250 by traded value, about 7.5 min).
- Real cross-check, 2026-12-07: NIFTYBEES 295.1, RELIANCE 1339.0, TCS 2664.6; close and volume
  equal the bhavcopy. Works on the v2 host only; v1 answers 403.
- Found: SmartAPI history is split- and bonus-adjusted (2005-01-03: TCS 8.0x, NIFTYBEES 10.0x,
  HDFCBANK 20.0x lower than the bhavcopy; MARUTI equal). The planned SmartAPI backfill was
  removed; the store now refuses candles fetched over 10 days after their session. Twelve
  adjusted 2005 rows were moved to `raw/smartapi/quarantine/`.
- Open: the history itself (2005 to today) must come from bhavcopy files or a licensed vendor;
  then the real-data check below.
- The old layout with ISIN and trade-count columns has not been tested with a real file.

## Note (2026-12-09, ADR 0014)

The full-history real-data check moves to P0-13. This ticket closes with the bhavcopy parser
(old and UDiFF), the SmartAPI recent-bars path and a real-data check on the two bhavcopy files
already held.
