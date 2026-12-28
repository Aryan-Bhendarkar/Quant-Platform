# Proposal: backfill exchange fee, IPFT and STT from NSE circulars (P0-16)

- Date: 2026-12-13
- Status: applied 2026-12-13 (PR #18), verified 2026-12-28: all 8 exchange-fee, 3 IPFT and 3 STT rows
  are in `config/costs.yaml`; ETF STT by instrument is in `charges()`; boundary tests, the pinned
  earliest date and the `verification` field are in `tests/test_costs.py`. The unsourced periods
  were settled by ADR 0019 (and the SEBI fee is now sourced from 2009-07-01). The stock discount
  under "Not modelled" is still not modelled.
- Zone: protected (the cost table). Not edited here; apply in an owner-mode session.
- Evidence: the circulars below, fetched from NSE and read in full. Cached under
  `QP_DATA_DIR/raw/nse/` with SHA-256 in `manifest_nse.csv`.

## Why

The cost model raises for any date before 2023-07-01. These three components can now be sourced
back to 2005. Each NSE circular quotes the rate it replaces, and the quotes chain with no gap
from 2005 to 2026, so no transaction-charge change is missing in between.

## Exchange fee, capital market, per side

Rs per lakh / 10 = bps. Where the charge was slab-based, the **highest** (first) slab is used: a
retail backtest cannot know its broker's monthly volume, and the higher cost is the safe error.

| From | Rs per lakh | bps | Circular |
| --- | --- | --- | --- |
| 2005-09-20 | 4.00 | 0.40 | NSE/F&A/6665 (stated as current; start date not sourced) |
| 2005-10-01 | 3.50 | 0.35 | NSE/F&A/6665 |
| 2009-10-01 | 3.25 | 0.325 | NSE/F&A/13028 |
| 2021-01-01 | 3.45 | 0.345 | NSE/FA/46730 |
| 2023-04-01 | 3.25 | 0.325 | NSE/FA/56129 |
| 2024-04-01 | 3.22 | 0.322 | NSE/FA/61137 |
| 2024-10-01 | 2.97 | 0.297 | NSE/FA/64232 |
| 2026-03-01 | 3.0699 | 0.30699 | NSE/FA/73061 |

This corrects the table's unsourced 2023-07-01 boundary: the 0.325 rate applies from 2023-04-01.

Not modelled: the 2020-08-01 to 2023-03-31 discount (2.75, then lower on large volume) for EQ
stocks outside Nifty 50 and Next 50 (FA/45147, 46225, 47844, 49796, 50832, 51855, 53913).
Ignoring it overstates cost slightly, which is the safe direction.

## IPFT contribution, per side

| From | Rs per crore | bps | Circular |
| --- | --- | --- | --- |
| 2006-12-01 | 0.01 | 0.00001 | NSE/F&A/8337 |
| 2023-04-01 | 10 | 0.01 | NSE/FA/56129, FA/73061 |
| 2026-03-01 | 0.01 | 0.00001 | NSE/FA/73061 |

Corrected 2026-12-13 while applying: the first and last rows read 0.000001 bps (10 times too
small), and the first started at 2005-09-20, inferred from a 2023 circular. F&A/8337 sets the
Rs 0.01 rate from 2006-12-01 and calls it a revision; the rate before it is not sourced.

On 2026-03-01 NSE moved Rs 9.99 per crore from IPFT into the transaction charge. The total is
unchanged (Rs 307), so no result priced with today's table is wrong.

## STT, delivery equity

| From | Buy bps | Sell bps | Circular |
| --- | --- | --- | --- |
| 2005-06-01 | 10 | 10 | NSE/F&A/6164 |
| 2006-06-01 | 12.5 | 12.5 | NSE/F&A/7526 |
| 2012-07-01 | 10 | 10 | NSE/FATAX/20990, confirmed by FATAX/23500, 56235, 73524 |

## Also found: ETFs are overcharged

NSE/FATAX/23500 gives units of equity-oriented funds different STT from shares (no STT on
purchase, 0.001% on sale from 2013-06-01). The table charges ETFs 0.1% on both sides. Fixing this
needs an instrument type in `charges()`, so it is a code change, not only a table change.

## What this does not unblock

Pricing a date needs every component, and these are still unsourced: stamp duty before
2020-07-01 (it was set state by state), service tax before GST (2017-07-01), the SEBI turnover
fee before 2013-04-01, and brokerage before 2019-10-01. So 2008 still raises after this change.

Recommendation: take a separate decision (ADR) to use stated **upper-bound** assumptions for those
four, marked in every tear sheet. Without it the gate's 2008 period can never be priced. No such
assumption is included here.

## Tests to add

One per boundary (day before and day of), and move the pinned earliest priceable date. Mark the
new blocks as not contract-note verified, in a field the code can read.
