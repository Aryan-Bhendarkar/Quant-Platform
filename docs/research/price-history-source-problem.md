# Research brief: where 20 years of NSE price history can come from

- Date: 2026-12-09
- Blocks: P0-04 (real-data check), and through it P0-05, P0-06, P0-08 and every backtest
- Related: ADR 0012 (`prices_daily` schema), ADR 0013 (price sources)
- Purpose: state the problem precisely, with evidence, so sources can be researched and tested
  against one acceptance test.

## 1. What we need

Daily end-of-day data for NSE cash equities and ETFs, 2005-01-01 to today, with:

| # | Requirement | Why it matters |
| --- | --- | --- |
| R1 | **As-traded prices** (not adjusted for later splits, bonuses, rights, demergers) | CLAUDE.md rule 1: a value used at time t must have been knowable at t. Adjusted prices carry later events backwards. |
| R2 | **Every stock that traded**, including ones since delisted, merged or renamed | Rule 2: no survivorship bias. Backtests on today's survivors overstate returns. |
| R3 | **Stable identity across renames** (ISIN, or a symbol-change history) | A 2005 symbol must link to its later symbol, or its history splits in two. |
| R4 | Open, high, low, close, volume (turnover and trades are a bonus) | Momentum, volatility, ATR disaster stops, liquidity filters, costs. |
| R5 | **Permitted** to fetch and keep for personal use | NSE's Terms of Use forbid automated collection from its website. ADR 0017 (2026-12-12) permits our own low-rate requests for small files; ~5,450 bhavcopy files is bulk either way, so this requirement is unchanged for price history. |
| R6 | Low cost and low effort | Owner's constraint: free, and not 5,000 manual downloads. |
| R7 | Provenance we can record | Each row needs its source and retrieval time (`add-data-source` skill). |

From 2005 because the backtest gate (system spec §15) needs at least 12 years including 2008, 2020
and 2022, and the locked holdout starts on 2025-01-01.

## 2. What we have verified (real data, 2026-12-09)

### 2.1 NSE bhavcopy: correct, but no permitted automated route
- Two real files imported: 2005-01-03 (816 rows, 751 EQ) and 2026-12-07 (3,763 rows, 2,803 EQ).
- As traded, all series, includes every stock that traded that day.
- The **old layout (before mid-2024) has no ISIN column** in the early files, so renames cannot be
  linked from the file alone (R3).
- NSE Terms of Use: "systematic or automated data collection (including scraping, data mining,
  data extraction and data harvesting)" is prohibited. Driving a browser with a script is still
  automated collection. Manual download is allowed, but about 5,000 files for 2005 to 2026.
- **Updated 2026-12-12 (ADR 0017):** the owner now permits our own low-rate automated requests to
  NSE (≤ 4 a minute, cached, stop on a refusal). That does **not** change the conclusion here:
  ~5,450 bhavcopy files is bulk collection by any reading, so price history still comes from the
  third-party route in ADR 0014. What it changes is the small stuff — reference files and the
  circular archive — which no longer needs a human.

### 2.2 Angel One SmartAPI: works for recent days, not for history
- Login + daily candles work on host `apiconnect-v2.angelone.in`. The documented host
  `apiconnect.angelone.in` returned HTTP 403 "Access denied because of exceeding access rate" on
  the first candle request (a server-side fault reported on the SmartAPI forum since Sep 2026).
- **Recent data is exact.** 2026-12-07 close and volume equal the bhavcopy:
  NIFTYBEES 295.10, RELIANCE 1339.00, TCS 2664.60.
- **History is adjusted** (fails R1). SmartAPI vs bhavcopy for 2005-01-03:

  | Symbol | NSE close | SmartAPI close | Price ratio | Volume ratio | Reading |
  | --- | --- | --- | --- | --- | --- |
  | MARUTI | 470.35 | 470.35 | 1.000 | 1.000 | no split/bonus since: not adjusted for dividends |
  | TCS | 1353.25 | 169.16 | 8.000 | 8.000 | whole-number ratio: splits/bonuses |
  | LT | 976.80 | 108.53 | 9.000 | 9.000 | whole-number ratio |
  | NIFTYBEES | 216.25 | 21.63 | 9.998 | 10.000 | whole-number ratio (ETF unit split) |
  | HDFCBANK | 525.25 | 26.27 | 19.994 | 20.000 | whole-number ratio |
  | ICICIBANK | 371.35 | 67.52 | 5.500 | 5.500 | whole-number ratio |
  | RELIANCE | 543.85 | 60.94 | 8.924 | 8.925 | **not whole**: price-based factor (demerger) |
  | SBIN | 655.75 | 61.64 | 10.638 | 10.638 | **not whole**: price-based factor (rights) |
  | WIPRO | 754.20 | 42.43 | 17.775 | 17.778 | **not whole** |
  | ITC | 1313.15 | 18.00 | 72.953 | 72.937 | **not whole** |

  Volume is scaled by the same factor, so traded value is preserved. Non-whole ratios mean the
  broker applies price-based factors for rights issues and demergers; these cannot be recomputed
  from an action list alone without knowing the broker's formula.
- **Only stocks listed today** are in the scrip master (fails R2). Of the 751 EQ symbols traded on
  2005-01-03, **429 (57%) are not in today's scrip master under the same symbol**; they were
  **44% of that day's EQ traded value** (₹2,311 crore of ₹5,224 crore). Of the 100 most traded
  that day, 51 are missing. Some are renames, some are gone; examples to classify:
  BHARTI, TISCO, HEROHONDA, INFOSYSTCH, BAJAJAUTO, VSNL, SESAGOA, TATAMOTORS, REL, IPCL, HDFC,
  SATYAMCOMP, RANBAXY, ANDHRABANK, SYNDIBANK, ORIENTBANK, ALBK, VIJAYABANK, IDBIBANK, I-FLEX.
- Limits: 2 requests/s, 40/min, 2,000/h for candles, one symbol per request, up to 2,000 days per
  request. A full history pull of about 2,800 symbols takes about 6 hours.

## 3. The issues, and their impact

| Issue | Impact if ignored | Affected |
| --- | --- | --- |
| **I1. No permitted, automated, as-traded history** | Either 5,000 manual downloads, a paid licence, or adjusted data. | P0-04 |
| **I2. Adjusted history leaks the future** | Price-level rules (e.g. "price below ₹100", round-lot limits) see later splits; corporate-action quality checks (P0-05) see no events; volume-based liquidity filters are wrong by the same factor. | P0-05, P1-01, P1-06 |
| **I3. Share counts and costs** | With ₹25,000 across about 20 stocks (about ₹1,250 each), whether one share is affordable depends on the real price (TCS was ₹1,353, not ₹169, in 2005). Flat per-order fees weigh more on small orders. Adjusted prices make small-capital backtests wrong. | P0-03, P1-07, paper gate |
| **I4. Survivorship: delisted and merged stocks missing** | Backtests hold only the winners that survived. Momentum results are typically overstated; drawdowns understated (bank mergers of 2019–2020, failures like Satyam). | P0-06, P0-08, all gates, deflated Sharpe |
| **I5. Renames without ISIN in old files** | One company's history splits into two symbols; momentum and volatility windows break at the rename; universe membership (by symbol) fails to match prices. | P0-05, P0-06, P1-01 |
| **I6. Broker API reliability** | The 403 fault on v1 can return on v2; the evening fallback would fail and sessions stay pending (max 5, then halt). | Daily run |
| **I7. Rate limits** | The SmartAPI fallback takes about 7.5 min per evening (2-minute target missed); full pulls take hours. | Daily run, backfill |
| **I8. Two bhavcopy layouts and gaps** | NSE replaced the old CM bhavcopy with the UDiFF layout in July 2024; some dates may be missing in archives. The parser handles both layouts; gaps must be detected (P0-05). | P0-04, P0-05 |

Order of severity for results: I4 and I2/I3 change the numbers we would trust most; I5 silently
breaks histories; I1 is the cost of fixing them; I6 to I8 are operational.

## 4. Options so far

| Option | R1 as traded | R2 delisted | R3 identity | R5 permitted | Cost / effort | Status |
| --- | --- | --- | --- | --- | --- | --- |
| NSE bhavcopy by hand | yes | yes | partial (no ISIN before ~2010) | yes | free / ~5,000 downloads | fallback of last resort |
| SmartAPI history | **no** (measured) | no | token per current listing | yes | free / ~6 h automated | usable only as input to O3 |
| O3: SmartAPI history + corporate actions to undo adjustment, checked against ~1 bhavcopy per year | yes for splits/bonuses; rights/demergers corrected from measured gaps | no | partial | yes | free / ~40 downloads | proposed, not built |
| Upstox API v3 (free account) | **unknown** | unknown (ISIN-keyed: worth testing) | ISIN | yes (own account) | free / API: daily from Jan 2000, 10 years per request, 500 req/min | untested |
| Dhan API | no (adjusted, per Dhan FAQ) | unknown | — | yes | ₹499/month | not free |
| Fyers API | disputed | unknown | — | yes | free 5 years; ₹499/month for 25 years | not free for 20 years |
| Zerodha Kite historical | unknown | no (expired tokens not served) | — | yes | ₹500/month | not free |
| NSE Data & Analytics (licensed EOD) | yes | yes | yes | yes | paid; price unknown | ask for a quote |
| yfinance / Yahoo | no (auto-adjusted) | no | — | unofficial | free | rejected |
| Kaggle / GitHub dumps | unknown | unknown | unknown | provenance unknown, likely scraped | free | rejected unless provenance is clear |
| jugaad-data, nselib, nsepy | as NSE | as NSE | as NSE | scrape NSE's site (I1) | free | rejected |
| BSE bhavcopy / BSE price history | likely yes | yes | scrip code | **terms not yet checked** | free / manual | worth checking terms |

## 5. Research questions

For each candidate, the answers that decide it:

1. **Upstox API v3** (highest value to check)
   - Are daily candles adjusted for splits/bonuses? Test: TCS on 2005-01-03 must return close
     1353.25 if as traded (169.16 if adjusted like SmartAPI).
   - Can a **delisted ISIN** be queried (e.g. Satyam Computer, HDFC Ltd, Andhra Bank)? If yes,
     Upstox may solve I2 and I4 together.
   - Do the terms allow storing the data for personal research?
2. **BSE**
   - Do BSE's terms allow downloading bhavcopy archives or per-scrip price history (manually or
     by script) for personal use?
   - Does BSE's per-scrip history export cover a full date range in one file, including delisted
     scrips? That would make delisted names about 100 downloads, not 5,000.
3. **NSE**
   - Does the corporate actions page export CSV for a date range (how long), including splits,
     bonuses, rights, demergers, with ex-dates and ratios?
   - Is there an official symbol-change list (old symbol, new symbol, date) and a list of
     delisted securities with dates? (Solves I5 and part of I4.)
   - Does NSE Data & Analytics sell historical EOD cash-market data to individuals, and at what
     price? Is personal-research use covered?
   - Would NSE grant written permission for a low-rate personal download of bhavcopy archives?
     (The terms prohibit automated collection "without our express written consent".)
4. **Dhan, Fyers, Kite**: does any free tier serve **unadjusted** daily history or delisted
   instruments? (Current answers suggest no.)
5. **Index data** (for P0-06, same problem): historical Nifty 50 / Nifty 200 constituents and
   change notices from niftyindices.com: what history is available, and in what form?

## 6. Acceptance test for any source

A source is usable for history when, on real data:

1. **As traded:** closes for 2005-01-03 equal the bhavcopy for MARUTI 470.35, TCS 1353.25,
   RELIANCE 543.85, SBIN 655.75, NIFTYBEES 216.25 (to the paisa), and volumes match.
2. **Recent match:** closes for 2026-12-07 equal NIFTYBEES 295.10, RELIANCE 1339.00, TCS 2664.60.
3. **Delisted coverage:** at least three of the missing names in §2.2 that are truly delisted
   return data up to their last trading day.
4. **Identity:** renamed stocks link old and new symbols (by ISIN or a change list).
5. **Terms:** storing the data for personal research is allowed, in writing.
6. **Effort:** the full 2005-to-today load needs under a few hours of the owner's time.

`qp data broker` already runs checks 1 and 2 for SmartAPI; a new source gets the same command.

## 7. Next decisions

- If Upstox passes tests 1 and 3, it likely replaces SmartAPI for history (ADR update).
- If not, O3 (rebuild from SmartAPI + corporate actions, validated by yearly bhavcopy anchors)
  for listed stocks, plus a separate source for delisted names (BSE, if its terms allow).
- Manual bhavcopy download for all years stays the last option.
