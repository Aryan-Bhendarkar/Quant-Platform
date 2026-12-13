# Owner downloads

Save every file into `A:\qp-data\inbox\` with its original name, then run `uv run qp data inbox`
(once P0-10 is built; until then, just collect them there). If a page has moved, search NSE's
site for the name.

**Since ADR 0017 (2026-12-12) most of this list no longer needs the owner.** Code may fetch NSE
and NSE Indices files itself at 4 requests a minute through `qp.data.nse_web.nse_transport()`.
What is still owner-only, and why:

- **Section C** (about 60 verification bhavcopy files) — allowed by the budget, but it is the one
  place where an automated NSE download would be building price history, which ADR 0014 keeps on
  the third-party route. Ask before changing that.
- **Section D** — emails.
- Anything in the hundreds or thousands of files. ADR 0017 clause 7 keeps bulk out of code.

Sections A and B may be fetched by whichever ticket needs them (P0-13, P0-16), one at a time,
cached, stopping on a 403 or 429 rather than retrying. Downloading them by hand is still fine and
is still the fastest route when the owner is at the machine anyway.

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
