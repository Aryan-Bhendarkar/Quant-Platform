# P0-14: NSE MCP client and nightly cross-check

- Phase: 0
- Status: review
- Depends on: P0-01
- protected: no
- Spec: docs/research/nse-mcp-evaluation.md

## Goal

A small, polite client for NSE's official MCP servers, used for verification, index data and a nightly check.

## Acceptance criteria

- [x] `qp.data.nse_mcp`: JSON-RPC over HTTPS to `mcp.nseindia.in`; timeouts, retries with backoff, ≤ 1 call per second, local cache in `QP_DATA_DIR/cache/nse_mcp/`
- [x] Wrappers: `stock_history(symbol, end, months)` keeping only `series == 'EQ'` (or ETF series), `corporate_actions`, `index_history`, `index_valuation`, `market_breadth`, `market_mood`
- [x] Never calls `force_gc` (only listed read tools can be called)
- [x] Daily-run step: compare the previous session's closes of held and candidate stocks with SmartAPI; mismatch → alert and mark the session suspect (`nse_check`: every stored close of the previous session, bhavcopy preferred; a confirmed mismatch writes a `suspect` report in `checks/nse_mcp/` and fails the step)
- [x] Recorded fixtures for tests; no network in unit tests (recorded shapes, made-up values)

## Real-data check

- [x] RELIANCE, TCS, NIFTYBEES closes for 2026-12-07 match (1339.00, 2664.60, 295.10) through the client: 1339.0, 2664.6, 295.1, series EQ (2026-12-09).

## Notes (2026-12-09)

- NSE's server lags a day (on 2026-12-09 it held data up to 2026-12-08), so the check covers the
  previous session, after its decisions were made: it does not gate orders.
- Scope: the daily symbols and allowed ETFs. Bulk quotes (50 per call) screen them; every symbol
  not confirmed that way (no quote, another day, an error, a difference) is checked on `EQ`
  history for the session, at most 30 per run. Bulk quotes carry no series (asking for `HDFC`
  returned a 2023 row).
- Statuses in `checks/nse_mcp/<session>.json`: `ok`; `suspect` (a close confirmed different:
  the step fails, and the status stays `suspect` until a later check passes, e.g. after the
  session's bhavcopy is imported); `incomplete` (nothing confirmed, or over 10% unverified);
  `skipped` (server unreachable or no stored closes). Three sessions in a row without `ok` fail
  the run. A volume-only difference is a warning.
- Only validated answers about past dates are cached; cache writes are atomic and an unreadable
  cache file is ignored. History keeps series `EQ` only: every ETF checked so far trades as `EQ`.
- Quant review (2026-12-09): the first version failed open (a wrong close could be reported
  `ok` the next day, unverified symbols counted as fine, symbols missing from a reply vanished);
  fixed, with leakage-marked tests.
