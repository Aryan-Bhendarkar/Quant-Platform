# Owner downloads

**Updated 2026-12-13:** code may fetch NSE files at 4 requests a minute (ADR 0017), including the
verification files in section C. What is left for the owner is section D (the emails) and anything
in the hundreds of files.

Files saved by hand go into `A:\qp-data\inbox\` with their **original name** (the importer recognises
files by name and content), then run `uv run qp data inbox`. It files each one unchanged under
`raw/`, logs its SHA-256, and moves what it cannot validate to `inbox/rejected/` with a reason.
Nothing is deleted. `uv run qp data todo` lists what is outstanding. A repeat download named
`name (1).csv` is fine. The `<!-- todo: ... -->` comments are read by that command; leave them.

## A. Reference files (once now, then monthly)

| # | File | Where |
| --- | --- | --- |
| 1 | List of Companies Delisted from NSE (.xlsx) <!-- todo: reference delisted --> | nseindia.com → Regulations → Delisting (list of companies delisted) |
| 2 | Symbol change list, `symbolchange.csv` <!-- todo: reference symbolchange --> | nseindia.com → All Reports → symbol change |
| 3 | Name change list, `namechange.csv` <!-- todo: reference namechange --> | nseindia.com → All Reports → name change |
| 4 | Securities available for trading: `EQUITY_L.csv` <!-- todo: reference EQUITY_L --> | nseindia.com → Market Data → Securities available for trading |
| 5 | ETF list, `eq_etfseclist.csv` <!-- todo: reference eq_etfseclist --> | Same page → ETFs |
| 6 | Corporate actions, equity, one file per year 2005–current (`CF-CA-equities-…csv`; 22 files by 2026; redo the current year monthly) <!-- todo: corporate_actions --> | nseindia.com → Companies → Corporate Actions → Equity → date range = one year → Download CSV |
| 7 | Trading holidays, current year, `NSE_trading_holidays_<year>.csv` <!-- todo: holidays --> | nseindia.com → Resources → Holidays |
| 8 | A recent `REG_IND<ddmmyy>.csv` (surveillance flags; the daily run now fetches new days itself, so only older days are by hand. A day from before the nightly download began keeps its own date; a later day, or a second file for a day we hold, counts only from the session after a run first sees it. Never overwrite a filed copy) <!-- todo: reg_ind --> | nseindia.com → All Reports → REG_IND |
| 9 | Any one day's CM bhavcopy, to top up a missing session (old `cm<ddMMMyyyy>bhav.csv.zip`, or from 8 July 2024 UDiFF `BhavCopy_NSE_CM_0_0_0_<yyyymmdd>_F_0000.csv.zip`). Not tracked by `qp data todo`: the daily run reports a missing session itself | nseindia.com → All Reports → Archives → date → "CM – Bhavcopy" (from 8 July 2024: "CM-UDiFF Common Bhavcopy Final") |

Bhavcopy files are not only filed: `qp data inbox` also imports them into `prices_daily` (it waits
if the daily run is running; run it again later).

## B. Index history (once now; about one year per download, then top up when the list below says so)

From niftyindices.com → Reports → Historical Data, 2005 to today, both **Price** (file name
`<INDEX>_Historical_PR_<ddmmyyyy>to<ddmmyyyy>.csv`) and **Total Returns Index** (`…_TR_…`) where
offered. Files are filed by index and kind: `raw/index_history/<INDEX>/PR|TR/`.

| Index | Where |
| --- | --- |
| NIFTY 50 <!-- todo: index NIFTY_50 --> | niftyindices.com → Reports → Historical Data → Index = NIFTY 50, Price and Total Returns Index |
| NIFTY 200 <!-- todo: index NIFTY_200 --> | Same page → NIFTY 200 |
| NIFTY200 MOMENTUM 30 <!-- todo: index NIFTY200_MOMENTUM_30 --> | Same page → NIFTY200 MOMENTUM 30 |
| NIFTY 500 <!-- todo: index NIFTY_500 --> | Same page → NIFTY 500 |
| INDIA VIX (no Price/TRI split; available from 2010-07-19) <!-- todo: index_flat INDIA_VIX --> | niftyindices.com → Reports → Historical Data → India VIX (file `hist_india_vix_-…csv`) |

## C. Verification files (after P0-13 generates the list)

| Item | Where |
| --- | --- |
| Official CM bhavcopy for each date in `docs/owner-downloads-verification.md` (about 60 dates) <!-- todo: verification --> | nseindia.com → All Reports → Archives → select the date → "CM – Bhavcopy" (from 8 July 2024: "CM-UDiFF Common Bhavcopy Final") |

## D. Emails (once)

1. **NSE Data & Analytics, marketdata@nse.co.in** <!-- todo: manual -->: ask the price of
   historical CM bhavcopy 2005–2026 for an individual student doing non-commercial research (SEBI
   research data-sharing policy), and for written permission to download the public archive slowly
   for personal use.
2. **College library (BITS / Scaler)** <!-- todo: manual -->: ask whether students get CMIE Prowess
   or NSE data access.
