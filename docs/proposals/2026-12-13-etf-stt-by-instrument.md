# Proposal: STT depends on what is traded

- Date: 2026-12-13
- Status: applied 2026-12-13 (ADR 0019). One change from the text below: a non-equity fund is
  charged nil STT, marked `assumed`, instead of raising.
- Touches: `src/qp/validation/costs.py`, `config/costs.yaml` (protected)

## Problem

`charges()` applies share STT to everything. The approved ETFs are NIFTYBEES (equity-oriented
fund) and LIQUIDBEES (liquid fund). On a Rs 50,000 round trip in NIFTYBEES the table charges
Rs 100 of STT; the circulars say Rs 0.50. That is about **20 bps a round trip too high**, on the
instrument the index trend filter (P1-02) trades.

## Rates read (delivery-settled)

| Instrument | From | Buy | Sell | Source |
| --- | --- | --- | --- | --- |
| Share | as in the table today | | | unchanged |
| Equity-fund unit | 2005-06-01 | 10 bps | 10 bps | NSE/F&A/6164 |
| Equity-fund unit | 2006-06-01 | 12.5 | 12.5 | NSE/F&A/7526 |
| Equity-fund unit | 2012-07-01 | 10 | 10 | NSE/FATAX/20990 |
| Equity-fund unit | 2013-06-01 | **0** | **0.1 bps** (0.001%) | NSE/FATAX/23500 |

Still 0.001% on sale in NSE/FATAX/56235 (2023-04-01) and 73524 (2026-03-31).

**Liquid and other non-equity funds (LIQUIDBEES):** these circulars list no STT for them. That is
not the same as a source saying they are exempt. It needs the Finance (No. 2) Act 2004 definition
of a taxable securities transaction, which has not been read.

## Change

1. `charges(..., *, instrument)` with `instrument` one of `share`, `equity_fund_unit`,
   `other_fund_unit`. **Required, no default**: a forgotten argument must not pick a rate. No code
   outside the tests calls `charges()` yet, so this is cheap now.
2. `config/costs.yaml`: `stt` keyed by instrument; an `instruments:` map (`NIFTYBEES:
   equity_fund_unit`, `LIQUIDBEES: other_fund_unit`) with `instrument_of(symbol)`. An ETF not in
   the map raises; any other symbol is a share only if the caller says so.
3. `other_fund_unit` raises `CostsError` until its STT is sourced.

## Tests

- Share charges unchanged: the five golden round trips do not move.
- Equity-fund unit: day before and day of 2006-06-01, 2012-07-01, 2013-06-01, both sides.
- Equity-fund unit today: buy STT 0, sell STT 0.001% of turnover; other lines equal a share's.
- Missing or unknown `instrument` raises; `other_fund_unit` raises; unmapped ETF raises.
- GST base still excludes STT.

## Related gap, not covered here

`tax()` treats every trade as STT-paid equity. That is wrong for a liquid fund, and its rules have
not been sourced. Until they are, `tax()` must not be fed LIQUIDBEES trades (P1-03).
