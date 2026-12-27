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
- Statuses in `checks/nse_mcp/<session>.json`: `ok` (bulk quotes for the session, all
  confirmed); `sampled` (bulk quotes were for a later day, as after a catch-up: a fixed sample of
  30 confirmed on `EQ` history); `suspect` (a close confirmed different: the step fails);
  `incomplete` (nothing confirmed, or over 10% unverified); `skipped` (server unreachable or no
  stored closes). `ok` and `sampled` pass. Three sessions in a row without a pass fail the run.
  A volume-only difference is a warning.
- On a normal night (no catch-up) the bulk quotes must be for the checked session; if they are
  already past it, the one-day-lag assumption is wrong and the check reports `incomplete`
  (`lag_problem`), so three such nights fail the run instead of passing on samples.
  Changed 2026-12-27 (ADR 0024): when NSE had moved on and the whole sample was confirmed, the
  night is degraded and alerted, is still no pass, and is passed over in the count of three.
- Re-checks go to SmartAPI-sourced rows before bhavcopy rows; earlier mismatches are always
  re-checked in full, beyond the cap of 30.
- A `suspect` session stays suspect until a later check passes and confirms every symbol that
  differed, or the owner accepts it (ADR 0024); those symbols are re-checked first. Runbook: import the session's bhavcopy if the broker row was wrong; if NSE's
  own data changed, record the symbol with a reason in `checks/nse_mcp/accepted.json`
  (`{"YYYY-MM-DD": {"SYMBOL": "reason"}}`); the reason is copied into the report.
  The file is for the owner only: agents must not write it. Accepted symbols are logged as a
  warning on every run.
- Only validated answers about past dates are cached; cache writes are atomic and an unreadable
  cache file is ignored. History keeps series `EQ` only: every ETF checked so far trades as `EQ`.
- Quant review (2026-12-09): the first version failed open (a wrong close could be reported
  `ok` the next day, unverified symbols counted as fine, symbols missing from a reply vanished);
  fixed, with leakage-marked tests. Second round: catch-ups and old suspect sessions could lock
  the run (bulk quotes only cover the latest day); fixed with sampling, re-checking earlier
  mismatches first and the owner's accepted-differences file.
