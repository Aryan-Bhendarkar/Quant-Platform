# P0-14: NSE MCP client and nightly cross-check

- Phase: 0
- Status: todo
- Depends on: P0-01
- protected: no
- Spec: docs/research/nse-mcp-evaluation.md

## Goal

A small, polite client for NSE's official MCP servers, used for verification, index data and a nightly check.

## Acceptance criteria

- [ ] `qp.data.nse_mcp`: JSON-RPC over HTTPS to `mcp.nseindia.in`; timeouts, retries with backoff, ≤ 1 call per second, local cache in `QP_DATA_DIR/cache/nse_mcp/`
- [ ] Wrappers: `stock_history(symbol, end, months)` keeping only `series == 'EQ'` (or ETF series), `corporate_actions`, `index_history`, `index_valuation`, `market_breadth`, `market_mood`
- [ ] Never calls `force_gc`
- [ ] Daily-run step: compare the previous session's closes of held and candidate stocks with SmartAPI; mismatch → alert and mark the session suspect
- [ ] Recorded fixtures for tests; no network in unit tests

## Real-data check

- [ ] RELIANCE, TCS, NIFTYBEES closes for 2026-12-07 match (1339.00, 2664.60, 295.10) through the client.
