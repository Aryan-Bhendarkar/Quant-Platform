# Manual downloads check (2026-12-09)

222 files (217 + 5 added later the same day) from `A:\qp-data\inbox\` checked and moved unchanged into `A:\qp-data\raw\`.
SHA-256 for every file in `A:\qp-data\raw\manifest_manual.csv`.

| Set | Files | Coverage | Result |
| --- | --- | --- | --- |
| NIFTY 50, NIFTY 200, NIFTY 500 (Price + TR) | 6 × 22 | 2005-01-03 to 2026-12-08, 5,440 days each | Pass: no gaps, no duplicates, same dates as NIFTY 50 |
| NIFTY200 MOMENTUM 30 Price | 22 | 2005-04-01 (base date) to 2026-12-08 | Pass. Open/High/Low are "-" before late 2020 (close only) |
| NIFTY200 MOMENTUM 30 TR | 22 | 2005-04-01 to 2026-12-08, 5,379 days | Pass: same dates as Price, no jump at 2021/2022 join, TR/Price ratio never falls (2022+ files lack the Net TR column) |
| India VIX | 17 | 2010-07-19 to 2026-12-08 | Pass from 2010-07-19; 2008 to mid-2010 absent |
| Corporate actions | 22 | ex-dates 2005-01-18 to 2026-12-11, 42,389 rows | Pass (13 duplicate rows, harmless). Spot checks: RELIANCE bonuses 2009/2017/2024 + 2023 demerger, TATASTEEL split 2022 |
| Delisted list (.xlsx) | 1 | 460 delistings 2002–2026 | Pass. Does **not** include mergers (HDFC, RANBAXY, SATYAMCOMP, bank mergers): those come from symbol history / third-party data (P0-11) |
| EQUITY_L, ETF list, name change, symbol change | 4 | 2,644 / 367 / 2,350 / 1,090 rows | Pass |
| Holidays 2026 | 1 | 16 holidays | Pass |
| REG_IND081226 | 1 | 3,600 securities, 8 Dec 2026 | Pass |

Notes: the 18 May 2009 +17% index jump is real (election-result day). 2 Mar 2024 is a special
Saturday session with no VIX row; expected.

Layout: `raw/index_history/<INDEX>/<PR|TR>/`, `raw/index_history/INDIA_VIX/`,
`raw/corporate_actions/equity/`, `raw/reference/<kind>/<retrieved date>/`,
`raw/reference/holidays/`, `raw/surveillance/reg_ind/`. P0-10's importer must use this layout and
treat these files as already filed.
