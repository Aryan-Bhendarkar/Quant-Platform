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

## E. Index membership checks (P0-06; optional, no build waits on them)

**No longer owner-only as of ADR 0017 (2026-12-12):** three press releases is three requests, well
inside the 4-a-minute budget, so a session can fetch these itself through
`qp.data.nse_web.nse_transport()`. Kept here because downloading them by hand is still fine and is
faster if the owner is at the machine. Save these three NSE Indices press releases (niftyindices.com
→ Media → Press Release, or `https://www.niftyindices.com/Press_Release/<file>`) into
`A:\qp-data\inbox\`, then ask Claude to run the check. Each is a Nifty 50 change with effective
date shown; the check is that the named stocks are members the day before or after as stated.

| # | File | Nifty 50 change effective |
| --- | --- | --- |
| 1 | `ind_prs28082017.pdf` | 2017-09-29 (7 names: ACC, Bank of Baroda, Tata Motors DVR, Tata Power out) |
| 2 | `ind_prs20082020.pdf` | 2020-09-25 (Infratel, Zee out; Divi's Labs, SBI Life in) |
| 3 | `ind_prs23082024.pdf` | 2024-09-30 (Divi's Labs, LTIMindtree out; BEL, Trent in) |

**Nifty 200 is not in the marketcalls dataset** (it holds Nifty 50, Next 50, 100, 500, Midcap 150,
Smallcap 250 and sectors). If P0-08 needs the official Nifty 200 (it reproduces Nifty 200
Momentum 30), the Nifty 200 constituent files and every Nifty 200 review press release since 2015
are needed too. P0-15's liquidity universe does not need them.
