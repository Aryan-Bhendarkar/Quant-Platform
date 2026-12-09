# ADR 0012: `prices_daily` schema and import rules

- Status: accepted (sources decided in ADR 0013)
- Date: 2026-12-08

## Context
The spec names `prices_daily` but does not define its columns. NSE bhavcopy files come in two
layouts, and the old early files have no ISIN or trade count.

## Decision
- Columns: `date`, `symbol`, `series`, `isin`, `open`, `high`, `low`, `close`, `last`,
  `prev_close`, `volume`, `turnover`, `trades`, `as_of`. Prices are as traded, unadjusted.
- `as_of` is 16:30 IST on the session date, stored in UTC.
- Key: `date`, `symbol`, `series`. All series are kept; strategies filter later.
- One Parquet file per year under `QP_DATA_DIR/prices_daily/year=YYYY/`.
- A file with any suspect row is rejected whole. A day already stored is never overwritten; a
  differing file is refused.
- The source file is copied unchanged to `QP_DATA_DIR/raw/`, with its hash and import time.

## Consequences
- Corporate-action adjustment (P0-05) is derived from these rows, not written into them.
- An exchange correction needs a deliberate manual step.
- Rewriting a year file for each new day is cheap at this size.

## Alternatives considered
- One file per day: thousands of small files slow every backtest.
- Keep only the EQ series: stocks move between series, and history cannot be recovered later.
