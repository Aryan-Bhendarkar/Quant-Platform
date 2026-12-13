---
name: add-data-source
description: Use when adding or changing any external dataset in this project, such as prices, corporate actions, index membership, holidays, filings or news.
---

# Add a data source

1. **Official first.** Use the exchange, index provider or broker. If it cannot be fetched, ask the
   owner to download it. Never fill gaps from memory or unofficial lists.
2. **Terms.** Check that automated access and storage are allowed. Never commit market data: the
   repository is public. For NSE and NSE Indices hosts, ADR 0017 sets the budget (≤ 4 requests a
   minute, one at a time, cached, stop on a 403 or 429) and
   `qp.data.nse_web.nse_transport()` is the only permitted route — bulk backfills stay owner
   downloads.
3. **Provenance.** Record source, document or endpoint, and retrieval time beside the data.
4. **Raw is immutable.** Keep the downloaded file unchanged under `QP_DATA_DIR`; derive from it.
5. **Point in time.** Every row carries `as_of`. Keep earlier revisions; never overwrite history.
6. **Check the API.** Read the current documentation or installed source before writing calls.
7. **Quality tests first:** missing sessions against the calendar, duplicates, impossible prices,
   unexplained jumps, row counts. Failures stop the run and alert.
8. **Idempotent backfill.** Running twice changes nothing.
9. **ADR** for a new source or dependency.
10. **Real-data check.** Compare a few values by hand against the official document and show them.

`state.duckdb` has one writer, the daily run. Open it read-only everywhere else, including with
DuckDB skills or notebooks.
