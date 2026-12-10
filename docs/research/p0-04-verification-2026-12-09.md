# P0-04 verification against NSE (2026-12-09)

Checks of the stored prices against official NSE data: the NSE bhavcopy MCP server (raw bhavcopy,
`EQ` rows only) and the corporate-action files downloaded by hand into
`A:\qp-data\raw\corporate_actions\equity\` (22 files, 2005–2026).

## 1. NIFTYBEES, five sessions: SmartAPI rows vs NSE MCP

| Date | NSE MCP close | Stored close (`prices_broker`, SmartAPI) | Max OHLC difference | Volume difference |
| --- | --- | --- | --- | --- |
| 2026-12-01 | 296.51 | 296.51 | ₹0.00 | 0 |
| 2026-12-02 | 292.65 | 292.65 | ₹0.00 | 0 |
| 2026-12-03 | 292.68 | 292.68 | ₹0.00 | 0 |
| 2026-12-04 | 293.94 | 293.94 | ₹0.00 | 0 |
| 2026-12-07 | 295.10 | 295.10 | ₹0.00 | 0 |

The bhavcopy row for 2026-12-07 (`prices_daily`) also equals NSE MCP: open 293.93, high 295.35,
low 292.78, close 295.10, volume 5,745,135; its previous close 293.94 equals the 2026-12-04 close.
NSE MCP has no rows on 2026-11-10 and 2026-11-24, both holidays in `nse_holidays.toml`.

Earlier the same day: RELIANCE 1339.00 and TCS 2664.60 on 2026-12-07 matched across bhavcopy,
SmartAPI and NSE MCP (`docs/research/nse-mcp-evaluation.md`).

## 2. SmartAPI's adjusted 2005 prices vs NSE corporate actions

Ratio = bhavcopy close / SmartAPI close for 2005-01-03 (quarantined rows), compared with the
product of split and bonus factors whose ex-date is after 2005-01-03 in NSE's files.

| Symbol | Measured ratio | Splits and bonuses in NSE files | Result |
| --- | --- | --- | --- |
| MARUTI | 1.000 | none | match |
| TCS | 8.000 | bonus 1:1 in 2006, 2009, 2018 | match |
| LT | 9.000 | bonus 1:1 2006, 1:1 2008, 1:2 2013, 1:2 2017 | match |
| HDFCBANK | 19.994 | split ×5 2011, ×2 2019, bonus 1:1 2025 | match (20.000) |
| ICICIBANK | 5.500 | split ×5 2014, bonus 1:10 2017 | match |
| SBIN | 10.638 | split ×10 2014; rights 1:5 2008 | split explains 10; rights the rest |
| RELIANCE | 8.924 | bonus 1:1 2009, 2017, 2024 (×8) | rest 1.115 = rights 2020 + demerger 2023 |
| WIPRO | 17.775 | bonus 2:3 2010, 1:1 2017, 1:3 2019, 1:1 2024 (×8.889) | rest **2.000**: a 1:1 bonus is missing from the files |
| ITC | 72.953 | bonus 1:1 2010, 1:2 2016 (×3) | rest 24.3: the 2005 events are missing (face value is already ₹1 in 2010); about ×1.6 still unexplained |
| NIFTYBEES | 9.998 | not in the equity file (ETF) | not checkable here |

## Findings

1. Recent bars from both paths (bhavcopy, SmartAPI) equal NSE's official data exactly.
2. SmartAPI history is adjusted for splits, bonuses, rights and demergers, confirmed independently
   by NSE's own corporate-action records (five exact matches).
3. **NSE's corporate-action files have gaps in the early years** (WIPRO, ITC in 2005). P0-05 must
   not rely on them alone: unexplained one-day price jumps must be detected from raw prices and
   reconciled.
4. ETF corporate actions (e.g. NIFTYBEES unit split) are not in the equity file; another source
   is needed (P0-05).

## 3. First full SmartAPI fallback run (2026-12-10)

`qp run daily` for session 2026-12-09, no bhavcopy in the inbox, 252 symbols (ETFs + top 250):

- Took **51 minutes** (12:11 to 13:02 IST), beyond the 30-minute timeout of the scheduled task,
  which explains why the scheduled runs of 2026-12-09 19:57 and 2026-12-10 11:22 never finished.
  Cause: frequent HTTP 403 "exceeding access rate" (and AB1021 "Too many requests") from
  SmartAPI at 1.8 s spacing, each retried after 5, 15 and 30 s.
- 15 symbols failed after all retries; coverage 235 of 252 (93%), so the session passed.
- The anchor check refused PRIVISCL (ratio 1.0019) and PVRINOX (1.0009): SmartAPI's candle for
  2026-12-07 differs from NSE's official bhavcopy close, and NSE lists no corporate action for
  either in December 2026. So SmartAPI candles can differ from the official close by 0.1–0.2%
  for some stocks; the bhavcopy anchor caught both.

Changes: a 15-minute budget for SmartAPI requests (what was fetched is stored; later runs fetch
the rest), ETFs then the most traded stocks first, retries after 3 and 10 s, and a stop after 10
failures in a row.
