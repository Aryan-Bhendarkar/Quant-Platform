# Owner downloads (by hand only)

Save every file into `A:\qp-data\inbox\` with its original name, then run `uv run qp data inbox`
(once P0-10 is built; until then, just collect them there). Never automate these downloads
(NSE Terms of Use, ADR 0014). If a page has moved, search NSE's site for the name.

## A. Reference files (once now, then monthly)

| # | File | Where |
| --- | --- | --- |
| 1 | List of Companies Delisted from NSE (.xlsx) | nseindia.com → Regulations → Delisting (list of companies delisted) |
| 2 | Symbol change list | nseindia.com → All Reports → symbol change |
| 3 | Name change list | nseindia.com → All Reports → name change |
| 4 | Securities available for trading: `EQUITY_L.csv` | nseindia.com → Market Data → Securities available for trading |
| 5 | ETF list | Same page → ETFs |
| 6 | Corporate actions, equity, one file per year 2005–2026 (22 files) | nseindia.com → Companies → Corporate Actions → Equity → date range = one year → Download CSV |
| 7 | Trading holidays, current year | nseindia.com → Resources → Holidays |
| 8 | Today's `REG_IND<ddmmyy>.csv` (surveillance flags) | nseindia.com → All Reports → REG_IND |

## B. Index history (once now; about one year per download)

From niftyindices.com → Reports → Historical Data, 2005 to today, both **Price** and **Total
Returns Index** where offered:

- NIFTY 50
- NIFTY 200
- NIFTY200 MOMENTUM 30
- NIFTY 500
- INDIA VIX (from 2008)

## C. Verification files (after P0-13 generates the list)

`docs/owner-downloads-verification.md` will list about 60 dates. For each date: nseindia.com →
All Reports → Archives → select the date → "CM – Bhavcopy" (from 8 July 2024: "CM-UDiFF Common
Bhavcopy Final").

## D. Emails (once)

1. **NSE Data & Analytics, marketdata@nse.co.in**: ask the price of historical CM bhavcopy
   2005–2026 for an individual student doing non-commercial research (SEBI research data-sharing
   policy), and for written permission to download the public archive slowly for personal use.
2. **College library (BITS / Scaler)**: ask whether students get CMIE Prowess or NSE data access.
3. **NSE Data & Analytics, same address (P0-07):** ask whether an announcements tool is planned for
   NSE MCP, and whether low-rate personal automated fetching of announcements can be permitted in
   writing.
4. **TrueData (P0-07, optional):** request the Corporate Announcements API sandbox from
   truedata.in/products/marketdataapi. Ask the price, whether an individual may store the data for
   personal research, and whether past days can be replayed with original timestamps.

## E. News and filings (P0-07, pending ADR 0016 being accepted)

1. **Once, a test file:** nseindia.com → Companies → Announcements → pick the longest date range
   offered → download. Drop it in `A:\qp-data\inbox\` and tell Claude: the column names, whether a
   broadcast time column exists, the longest range allowed, and whether each row has a PDF link.
2. **Then daily, or weekly if the range allows 7 days:** same download, same folder. Do not
   automate it. Skipped days are permanent gaps; say so if you will not keep this up.
3. **Read BSE's terms by hand** (bseindia.com → Terms & Conditions, and `/robots.txt`). Write
   whether low-rate personal automated fetching is allowed in
   `docs/research/p0-07-news-source-evaluation-2026-12-12.md` section 11.
