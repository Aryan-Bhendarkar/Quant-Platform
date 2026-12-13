# P0-13 verification evidence, 2026-12-13

Command: `uv run qp data verify` against `prices_daily` (8.74 M rows, 2005-01-03 to 2026-12-10).
Full tables: `docs/research/verification-report.md`. Tolerance Rs 0.01 and 1 share, EQ rows only.

## Official files (A:\qp-data\raw\bhavcopy and inbox\verification)

| Date | Source stored | EQ rows matched | Only stored | Only official | Price / volume differences |
| --- | --- | --- | --- | --- | --- |
| 2005-01-03 | nse_manual | 751 | 0 | 0 | 0 / 0 |
| 2026-12-07 | nse_manual | 2,803 | 0 | 0 | 0 / 0 |

These two files are the ones the store was built from, so the match only proves the store still
equals them. They say nothing about the NSEDATA4ME (2005-2009) or TejHQ (2010 on) rows. Those need
the owner's 69 downloads (`docs/owner-downloads-verification.md`, seed 20261213); none is on disk.

## NSE MCP, 50 random symbol-months

Sample: seed 20261213, 10 symbol-months in each of 2022, 2023, 2024, 2025 and 2026 (to 2026-11),
50 different symbols, each with at least 15 stored EQ sessions in the month. `get_stock_history`,
`EQ` series only, 2 months back from the symbol's last stored session in the month.

- 50 compared, 0 failed to fetch, 45 identical.
- 1,022 rows matched; **0 price differences, 0 volume differences**; 0 NSE rows missing from the
  store; **5 stored rows that NSE MCP does not return**.
- The 5 are all on special weekend sessions, all from TejHQ: LIQUID 2024-01-20 (Sat), TITAN
  2024-03-02 (Sat), ASHAPURMIN, NRL and UPL 2026-02-01 (Sun, Budget Day). Either NSE MCP omits
  these sessions or TejHQ holds rows NSE never published. The prices look plausible, so the first
  is more likely, but only NSE's own files for those days settle it; they are in the download list.
  Until then the TejHQ 2024 and 2026 flags stay unverified.
- NSE MCP requests: 50 for the sample plus 1 to try HDFC's last day, which returned no rows.

## Delisted symbols

Stored with no missing session between first and last stored day (ordinary sessions only: dates
with under half the median row count, e.g. Sunday gold-ETF sessions, are ignored):

| Symbol | Last stored | Rows | Missing sessions |
| --- | --- | --- | --- |
| SATYAMCOMP | 2013-07-03 | 2,117 | 0 |
| RANBAXY | 2015-04-01 | 2,546 | 0 |
| HDFC | 2023-07-12 | 4,595 | 0 |
| ANDHRABANK | 2020-03-19 | 3,773 | 0 |
| SYNDIBANK | 2020-03-19 | 3,773 | 0 |
| ORIENTBANK | 2020-03-20 | 3,774 | 0 |

Not confirmed as the true last trading days: the delisted list on disk covers voluntary and
compulsory delistings, not these mergers, and NSE MCP has no HDFC history. Each last stored day is
in the download list.

## Verified flags

2 of 24 source-years verified (`nse_manual` 2005 and 2026, trivially). The other 22
(`nsedata4me` 2005-2009, `tejhq` 2010-2026) are unverified because 0 of the 2 needed official dates
are on disk. NSE MCP agreement never grants a flag; an unexplained MCP difference withholds one.

## Gate rules, after review

A third-party year is verified only when at least 2 official dates in 2 different quarters match
with zero differences. This is sampled assurance, not a full check of every session; the flag
carries a `basis` field saying so. `nse_manual` years are verified only as store integrity (the
rows were built from those files). A file with several trade dates or no EQ rows is never clean.

## Surprises

- The store holds 22 weekend dates; those with full coverage are real special sessions. A naive
  "missing session" count flagged 2 per delisted symbol until thin sessions were excluded.
- TejHQ/NSE MCP disagree only on session existence, never on a price or volume.
