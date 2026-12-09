# Evaluation: NSE's official MCP servers

- Date: 2026-12-09
- Tested from: Claude cloud workspace, plain HTTPS JSON-RPC (no login, no API key)
- Related: ADR 0014, tickets P0-13 and P0-14

## What they are

NSE publishes two free, read-only MCP servers. No login or API key. Each tool response carries a
SEBI disclaimer: "for educational and research purposes only".

| Server | URL | Server name | Content |
| --- | --- | --- | --- |
| nse-bhavcopy | `https://mcp.nseindia.in/bhavcopy/cm/mcp` | `nse-bhavcopy-redis-mcp` 1.0.0 | End-of-day data from official bhavcopy files, rolling 5-year window |
| cm-market | `https://mcp.nseindia.in/cmmkt/mcp` | — | Delayed live snapshots (refresh every 1–5 minutes) |

Cache status on 2026-12-09: 3,439,060 records, 7,132 symbols, 1,233 dates,
`cache_from` 2021-12-09, `cache_to` 2026-12-08, retention 5 years.

## Tools

### nse-bhavcopy (25 tools)

| Tool | Arguments | Use for us |
| --- | --- | --- |
| `get_stock_history` | symbol, months (≤3 per call), endDate | Verification of raw OHLCV; chain with `next_end_date` |
| `get_ltp_by_date` | symbol, date | Spot-check a close (beware series mixing, below) |
| `get_bulk_quote` | symbols | Latest close for many symbols in one call |
| `get_corporate_actions` | symbol, fromDate, toDate | Ex-dates and adjustment factors; cross-check our actions table |
| `get_index_history` | indexName, months (≤12 per call), endDate | Index OHLC + P/E, P/B, dividend yield, turnover |
| `get_index_snapshot` | date, filter | All ~170 indices for a date, with valuation ratios |
| `get_index_valuation` | indexName, months, date | P/E, P/B, DY percentile within its range: valuation regime |
| `get_market_breadth` | date | Advances, declines, A/D ratio: breadth regime |
| `get_market_mood` | date | India VIX level and changes, index and stock breadth |
| `get_index_movers`, `compare_indices`, `get_index_performance` | — | Sector rotation research |
| `get_top_by_volume`, `get_top_movers` | date, n | Liquidity and event screens |
| `get_52_week_high_low`, `get_volatility`, `moving_average`, `get_volume_analysis`, `get_price_performance`, `compare_stocks`, `get_stock_vs_index` | — | Convenience analytics (we compute our own) |
| `search_symbols`, `nse_lookup_symbol` | query | Symbol lookup |
| `get_cache_status` | — | Data freshness check |
| `force_gc` | — | Server maintenance. **Never call.** |

### cm-market (18 tools)

Live (delayed) quotes for equities, indices, gainers/losers, SME, bonds, call auction, plus
"open bell", "closing bell" and "market wrap" summaries. Useful for Present mode (P2-10) and the
morning brief; not used for decisions.

## Acceptance checks run

| Check | Result |
| --- | --- |
| RELIANCE close 2026-12-07 = 1339.00 | **pass** (1339.0) |
| TCS close 2026-12-07 = 2664.60 | **pass** (2664.6) |
| NIFTYBEES close 2026-12-07 = 295.10 | **pass** (295.1) |
| Oldest date available | 2021-12-09 (5-year window) |
| Delisted HDFC Ltd (merged July 2023) | **fail**: symbol `HDFC` returns series `W3` rows (another instrument), not HDFC Ltd equity |
| Corporate actions for TCS 2021–2026 | pass: 26 events with ex-dates and adjustment factors |

## Findings that change how we use it

1. **Raw prices.** Several tools state that prices are unadjusted. Good for verifying our raw store.
2. **5-year window only.** It cannot replace 2005–2021 history.
3. **Series mixing.** Symbols are not unique across series. For `HDFC` the server returned `W3`
   rows, and HDFC Ltd's `EQ` rows for that period were not returned. Rule: always read
   `get_stock_history` and keep only `series == "EQ"` (or the ETF series), never trust
   `get_ltp_by_date` alone, and never use the server as evidence about delisted stocks.
4. **Per-call limits.** 3 months per stock-history call, 12 months per index-history call. Keep
   calls few and slow (well under 1 per second); results are cached locally.
5. **Terms.** Free, official, labelled for education and research. Light, programmatic use for
   verification and daily cross-checks fits that label. Do not mirror the whole window, do not
   redistribute, and record `source = nse_mcp` on anything derived from it.

## Decision

Use NSE MCP for (a) verifying third-party history from 2021-12-09 onward, (b) a daily cross-check
of the previous session's closes for held and candidate stocks, (c) index history with valuation
ratios, breadth and VIX, (d) corporate-action cross-checks. Do not use it for delisted history.
