# ADR 0014: Price history from verified third-party copies of NSE bhavcopy

- Status: accepted
- Date: 2026-12-09
- Supersedes: the "History" part of ADR 0013 (SmartAPI stays for recent bars and the daily run)
- Amended by: ADR 0017 (the Context's "NSE forbids automated downloads from its website" is now
  "NSE's terms forbid it; the owner permits our own low-rate requests". The decision stands: at
  ~5,450 files, bhavcopy history is bulk, which ADR 0017 clause 7 keeps on the third-party route)
- Evidence: `docs/research/price-history-source-problem.md`, `docs/research/nse-mcp-evaluation.md`

## Context
Backtests need as-traded daily bars from 2005 for every stock that traded, including delisted and
renamed ones. SmartAPI history is adjusted and survivor-only. NSE forbids automated downloads from
its website; manual download is about 5,450 files. A Nifty 100 momentum test elsewhere fell from
21.5% to 7.8% CAGR once delisted and removed stocks were included, so survivor-only results are
not usable for decisions.

Two open datasets rebuild NSE bhavcopy into Parquet:
- **TejHQ** (`tejhq/indian-markets` on Hugging Face; code `tejhq/tej-bazaar`, MIT): NSE from
  2010-01-04, raw and adjusted trees, delivery data, ISIN from 2012, daily updates. Holds no
  exchange licence; free for personal and research use.
- **NSEDATA4ME** (`ancap97/NSEDATA4ME`, GPL v3): snapshot from 2005-01-03 with delisted stocks,
  ISIN-based renames, raw prices kept (`adjusted=False`). One maintainer, no review history.

NSE's official MCP server serves raw bhavcopy data for the last 5 years (from 2021-12-09).

## Decision
1. **History sources.** 2010 onward: TejHQ raw tree. 2005-01-03 to 2009-12-31: NSEDATA4ME
   snapshot (raw, `adjusted=False`). Data only: we do not vendor, import or run either project's
   code, and never run NSEDATA4ME's `sync` (it downloads from NSE's website).
2. **Verification before use.** A source is accepted only when, on raw close and volume for
   `EQ` rows, it matches:
   - 60 official bhavcopy files downloaded by hand (dates chosen by `qp data verify-plan`,
     spread over every year, plus dates around large splits, demergers and bank mergers), and
   - the 2 files already imported (2005-01-03, 2026-12-07), and
   - NSE MCP `get_stock_history` (series `EQ` only) for 50 random symbol-months after 2021-12-09.
   Target: zero mismatches above ₹0.01 or 1 share. Any year that fails is replaced by manual
   official files for that year.
3. **Delisted coverage check.** SATYAMCOMP, RANBAXY, HDFC (Ltd), ANDHRABANK, SYNDIBANK and
   ORIENTBANK must appear up to their last trading day in the accepted history.
4. **Provenance.** Every price row carries `source` (`tejhq`, `nsedata4me`, `nse_manual`,
   `smartapi`, `nse_mcp`) and `retrieved_at`. Raw files stay in `A:\qp-data\raw\` untouched.
5. **Raw plus factor.** Store raw prices and a cumulative `adj_factor` built from our own
   corporate-actions table. Signals use adjusted returns; sizing, costs and price filters use raw
   prices.
6. **Survivor-only data cannot pass a gate.** Any backtest whose universe was built from data
   without delisted coverage is stamped `SURVIVOR_ONLY` and the backtest gate refuses it.
7. **Universe.** A rules-based liquidity universe (top 200 by 6-month median traded value,
   rebuilt monthly, point-in-time) for all years. Official index membership from the
   `marketcalls/india-index-pit-universe` dataset (MIT, from 2015) and NSE press releases is used
   to cross-check it and for index-replication tests (P0-08).
8. **Daily updates.** SmartAPI candles for the latest sessions (as in ADR 0013), with a nightly
   cross-check of the previous session's closes for held and candidate stocks against NSE MCP.
9. **Asked, not assumed.** The owner emails NSE Data & Analytics for written permission or a
   licence for the official archive. If granted, official files replace third-party copies and
   provenance is upgraded; nothing else changes.

## Consequences
- Manual work drops from ~5,450 files to ~60 verification files plus ~10 reference files.
- The paper can state: "NSE bhavcopy via public third-party rebuilds, verified against N official
  files with zero mismatches."
- GPL code stays out of the repo; only data is used.
- If either dataset disappears, the raw copy we keep and the verification report still stand.

## Alternatives considered
- 5,450 manual downloads: correct but about 23 hours.
- Automating downloads from NSE's website (any method, including browser agents): against NSE's
  terms. Rejected.
- NSE MCP for history: only 5 years and unreliable for delisted symbols.
- Broker APIs (SmartAPI, Kite, Upstox, Dhan): adjusted and survivor-only.
- Paid NSE archive: clean, but wait for the reply to the email first.

## Notes

- 2026-12-11 (P0-12): downloads use plain HTTPS GETs pinned to the revision, not
  `huggingface_hub` (no new dependency; each TejHQ file's SHA-256 is checked against the one
  Hugging Face publishes). `retrieved_at` and the revision are kept per download in
  `raw/third_party/<source>/<revision>/manifest.json`; rows carry `source`. An official file
  replaces a third-party day only when it confirms every stored row.
