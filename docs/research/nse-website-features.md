# NSE website and MCP: what to use for better decisions

- Date: 2026-12-09
- Rule: everything here comes from NSE's own pages or files, fetched **by hand**, by **low-rate
  automated request** (≤ 4 a minute through `qp.data.nse_web.nse_transport()`; ADR 0017, which
  replaced the earlier ban as of 2026-12-12), through **NSE MCP** (official, light use), or
  through the **broker API**. Still never: bulk backfills, browser automation of nseindia.com, or
  retrying around a 403.
- Every idea below is a *candidate*. It earns a place only by passing the validation gates.
- Paths are as of Dec 2026; NSE moves pages. If a path is wrong, search the site for the name.

Legend for **Route**: `M` = manual download (since ADR 0017, most `M` rows may instead be fetched
by code at ≤ 4 requests a minute), `MCP` = NSE MCP tool, `API` = broker API,
`D` = already in the third-party daily datasets (TejHQ / NSEDATA4ME).

## 1. Prices, liquidity and market regime (core inputs)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| CM bhavcopy (OHLC, volume, traded value, trades) | All Reports → Archives → CM Bhavcopy | D, M (verification), MCP | Every signal, universe, costs | P0 |
| Security-wise delivery % | All Reports → "Full Bhavcopy and Security Deliverable data" | D | Delivery % separates investment buying from speculation; candidate momentum/quality feature | P1 research |
| Index history incl. TRI | niftyindices.com → Reports → Historical Data | M, MCP `get_index_history` | Benchmarks, trend filter, momentum index replication | P0 |
| Index P/E, P/B, dividend yield | Same; MCP `get_index_valuation`, `get_index_snapshot` | MCP | Valuation regime: scale risk down when Nifty P/E is in its top decile | P1 research |
| India VIX | niftyindices / MCP `get_market_mood` | MCP | Volatility regime; vol-target input | P1 |
| Market breadth (advances/declines) | MCP `get_market_breadth` | MCP | Breadth regime: narrow rallies fail more often | P1 research |
| 52-week high/low | Bhavcopy-derived; MCP `get_52_week_high_low` | D | Nearness to 52-week high is a documented momentum signal (George & Hwang) | P1 research |
| Top traded by value | MCP `get_top_by_volume` | MCP | Liquidity screen; confirms universe | P1 |

## 2. Risk filters (avoid losses: highest value per effort)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| **Surveillance flags per stock** (ASM, GSM stage, ESM, high promoter encumbrance, IBC) | All Reports → daily `REG_IND<ddmmyy>.csv` | M daily → later MCP/API if offered | Hard exclusion in the risk engine: never buy a stock under GSM/ASM/ESM or IBC; tighter caps on high encumbrance | P1 (risk engine) |
| Trade-for-trade series (BE, BZ) | Bhavcopy `series` | D | Exclude: no intraday netting, weak liquidity | P0 |
| Suspended and delisted lists | Regulations → Listing compliance; Delisting page | M | Universe hygiene; correct exits in backtests | P0 |
| Price band changes | All Reports → price band files | M | Avoid stocks whose band was cut to 2–5% (fills fail) | P1 |
| F&O ban list (we don't trade F&O) | All Reports → securities in ban | M | Signal of crowded speculation in the underlying; research only | Research |

## 3. Corporate events (correct data and event signals)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| Corporate actions (splits, bonus, rights, dividends, demergers) | Companies → Corporate actions | M (yearly CSV), MCP `get_corporate_actions` | Adjustment factors; GTT stop re-sync after events | P0 |
| Board meetings / results calendar | Companies → Board meetings; Financial results | M, later API | Avoid entering just before results; date input for post-results drift | P1 |
| Financial results filings | Companies → Financial results | M / news job | Earnings surprise for post-results drift (documented anomaly) | P4 |
| Corporate announcements | Companies → Announcements | News job (P0-07) | Claude features; pre-open veto on bad news | P0-07, P2-12 |
| Insider trading (PIT) disclosures | Companies → Insider trading | M | Clustered insider buying is a documented positive signal; selling is weaker | P4 research |
| Promoter pledge / encumbrance (SAST) | Companies → Pledged data; SAST | M | Rising pledge = forced-selling risk; risk flag | P1 risk |
| Shareholding pattern (quarterly) | Companies → Shareholding pattern | M | Promoter/FII/DII ownership changes; quality feature | Research |
| Buybacks, open offers, delisting offers | Companies → Corporate actions / offers | M | Event context; exclude from momentum during offer windows | Research |

## 4. Flows and positioning (market regime)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| FII/DII cash market activity (daily, provisional) | Market data → FII/DII trading activity | M | Flow regime feature; strong FII outflows raise risk | Research |
| Bulk and block deals | Market data → Bulk/Block deals | M | Large informed trades in a stock; event feature | Research |
| Participant-wise open interest (FII index futures long/short) | All Reports → derivatives participant OI | M | Positioning regime for the trend filter | Research |
| Option chain put/call ratio | Option chain | — | Sentiment; noisy, low priority | Skip for now |

## 5. Index events (event-driven ideas)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| Index inclusion/exclusion press releases | niftyindices.com → Press releases | M | Flows around rebalancing effective dates (index effect); also point-in-time membership | P0-06, research |
| Index methodology documents | niftyindices.com | M | Replicate Nifty 200 Momentum 30 exactly (P0-08) | P0 |

## 6. Calendar, costs and rules (keep the system correct)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| Trading holidays, special sessions | Resources → Holidays | M (yearly) | Session calendar (ADR 0011) | Done/P0 |
| Pre-open session rules and data | Market data → Pre-open | MCP live | AMO timing, pre-open veto (P2-12) | P2 |
| Circulars (STT, charges, lot rules, settlement changes) | Resources → Circulars | M, watch monthly | Keep the cost model and risk rules current | Ongoing |
| Reference: EQUITY_L, ETF list, symbol changes, name changes | Market data → Securities available for trading; All Reports | M | Security master | P0 |

## 7. Live context while the laptop is on (Present mode)

| Feature | Where | Route | How it helps | Phase |
| --- | --- | --- | --- | --- |
| Delayed quotes, gainers/losers, index quotes | MCP cm-market tools | MCP | Present-mode watch and alerts (decisions still use the evening run) | P2-10 |
| Open bell / closing bell / market wrap | MCP `cm_get_open_bell`, `cm_get_closing_bell`, `cm_get_market_wrap` | MCP | Morning brief and daily Telegram summary | P2-05 |

## Priority (what to build first)

1. **Now (P0):** bhavcopy history (ADR 0014), reference files, corporate actions, index history and
   valuation, trade-for-trade exclusion.
2. **With the risk engine (P1):** surveillance flags (REG_IND), pledge flags, price band cuts,
   results-calendar blackout, VIX and breadth inputs.
3. **Research queue (P1–P4):** delivery %, 52-week-high nearness, post-results drift, insider
   buying, index inclusion effect, FII flows and positioning. Each goes through `/new-strategy`
   with a hypothesis file and the trial ledger.
