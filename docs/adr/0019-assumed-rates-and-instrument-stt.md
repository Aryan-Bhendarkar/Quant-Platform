# ADR 0019: assumed rates for unsourced periods, and STT by instrument type

- Status: accepted (owner delegated the choice on 2026-12-13)
- Date: 2026-12-13

## Context

Sourced rates stop at 2020-07-01, so the 2008 and early-2020 gate periods in
`config/validation.yaml` could not be priced, and neither could any walk-forward that needs
history before them. `charges()` also billed ETFs the share STT: about 20 bps too much on a
NIFTYBEES round trip. The owner lives in Karnataka.

## Decision

Price from 2005-09-20 (the first `exchange_fee` block; 2005-01-03 to 2005-09-19 stays unpriced).
Where nothing is sourced, use the values below, mark each block
`assumed`, and return the affected lines in `Charges.assumed` and `rate_verification()`.
**Any tear sheet, gate report or comparison built on a line marked assumed must say so.**

| Component | Period | Value | Basis |
| --- | --- | --- | --- |
| Brokerage, DP charge | before 2019-10-01 | today's discount-broker schedule, carried back; **not an upper bound** (full-service brokers then charged more) | the question is whether a strategy survives the owner's costs |
| Service tax | before 2017-07-01 | 18% | above every historical rate (10.2% to 15%, not sourced here) |
| SEBI fee | before 2009-07-01 | 0.01% per side | highest SEBI turnover rate read (Schedule III, broker fee) |
| IPFT | before 2006-12-01 | Rs 10 per crore | highest IPFT rate read |
| STT, non-equity fund units | all dates | nil | STT Rules 2004 list only shares and equity-fund units |

Stamp duty before 2020-07-01 is not assumed: Karnataka Stamp Act Article 37(b), on each side,
Re 1 per Rs 10,000 "or part thereof" and 30 paise from 2017-04-01 (Act 17 of 2017). Turnover is
rounded up per order, and the Rs 50 per-note cap of 2010 is ignored.

`charges()` and `rate_verification()` take a required `instrument`: `share`,
`equity_fund_unit` or `other_fund_unit`. Approved ETFs are mapped in `config/costs.yaml`.

## Consequences

- `charges()` prices from **2005-09-20**, not from 2005: 2005-01-03 to 2005-09-19 is not priced
  (it raises). Open owner decision: leave it unpriced, or add an assumed `exchange_fee` block at
  the highest rate seen (Rs 4 per lakh) like the other early components. `charges()` prices
  2008-09, February to June 2020 and 2022. **`tax()` does not reach as far**: its rates start at 2008-04-01 (short-term) and
  2018-04-01 (long-term), so an after-tax run cannot yet cover the 2008 window or a pre-2018
  long-term hold.
- The Karnataka text comes from non-official compilations (PRS to 2015, Indian Kanoon to
  December 2019). A change between January and June 2020 would not show in either.
- Brokerage before 2019 is **not an upper bound**: full-service brokers then charged more. A
  gate that passes only on old data should be re-run at 0.50% a side before it is trusted.
- `Charges.assumed` only labels. Nothing yet makes a report or gate fail on it: P1-03's tear sheet
  must list every assumed line with its share of total cost, and say so when a gate period is
  priced mostly from assumed rates.
- `tax()` and `charges(symbol=...)` check an instrument against `etf_instruments`, so an unmapped
  or mislabelled ETF raises instead of being priced as a share.
- A backtest says "what the owner would pay", not "what was paid then".
- `tax()` raises on a non-equity fund (LIQUIDBEES). Its gains and dividends are taxed at slab
  rate, which needs the owner's bracket. Needed before a backtest that holds it reports
  after-tax returns.
- The nil STT on liquid funds rests on the Rules and a government summary; the Act's text was
  not reachable. A contract note for a LIQUIDBEES sale would settle it.
- Stamp duty assumes one state for all history. It changes if the owner moves before 2020 data
  matters to a decision, which it should not.

## Alternatives considered

- Leave unsourced periods unpriced: no 2008 or 2020 stress test, the drawdowns that matter most.
- 0.50% a side brokerage before 2019: would reject strategies on a cost the owner will never pay.
- Stamp duty at the highest state rate (5 bps): a real statute covers the owner's state.
- Keep pricing ETFs as shares: safe direction, but 20 bps per NIFTYBEES round trip distorts the
  index-ETF benchmark and risk-off choices.
