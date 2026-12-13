# Proposal: assumed rates where no source was found (P0-16)

- Date: 2026-12-13
- Status: applied 2026-12-13 as ADR 0019, which records what changed: the owner lives in
  Karnataka (statute found, so stamp duty is sourced) and the SEBI ceiling used is 0.01%.
- If approved: a new ADR records it, blocks carry `verification: assumed`, `rate_verification()`
  reports it, and every result priced with one must say so (acceptance criterion on P1-03/P1-09).

Round trip = one buy and one sell. bps are of the position value.

| Component, unsourced period | Proposed value | Basis | Effect, bps per round trip |
| --- | --- | --- | --- |
| Stamp duty, before 2020-07-01 | **Depends on your state** (below) | state levy | 2 or 10 |
| Service tax, before 2017-07-01 | 18%, same base as GST | today's GST rate; secondary sources give 10.2% to 15% | about 2.3 on Rs 50,000, 0.8 on Rs 1.5 lakh (at most about 1 above the real rate) |
| SEBI fee, before 2009-07-01 | Rs 20 per crore per side | highest rate seen in any source read | 0.04 |
| IPFT, before 2006-12-01 | Rs 10 per crore per side | highest rate seen | 0.02 |
| Brokerage and DP charge, before 2019-10-01 | Angel One's 2019-10-01 schedule carried back | see below | Rs 50,000: 12; Rs 1.5 lakh: 4 (before tax) |

## Stamp duty

Before July 2020 each state set its own rate, charged on the contract note, so on **both** sides
(today's duty is buy only). What was read:

- Maharashtra, from June 2006: delivery 0.01% (1 bp). NSE/MEM/7627, enclosed Form A.
- Telangana, from 2015-07-23: 0.01%, at most Rs 100 a note. NSE/COMP/31775.
- Uttar Pradesh: Rs 10 per Rs 20,000 (5 bps) until a notification of 2008-02-08 cut it to 40
  paise per Rs 20,000 (0.2 bps), capped at Rs 1,000. NSE/MEM/11287.

Other states were not surveyed, so 5 bps is the highest **seen**, not a proven maximum.

- If you are in Maharashtra or Telangana: 1 bp per side (2 bps a round trip).
- Otherwise, or if you prefer the cautious number: 5 bps per side (10 bps a round trip).

## Brokerage

Ticket P0-16 ("Out of scope") already says to use the 2019-10-01 schedule and say so. That is a
statement about what *you* would pay, not an upper bound on what a broker charged in 2008. A true
upper bound would be a judgement with no source, for example 0.50% per side: **100 bps a round
trip**, enough to fail most monthly strategies for a cost you would never pay.

Recommended: carry the Angel One schedule back, and have P1-03 also report one sensitivity run at
0.50% per side.

## What approval would give

Earliest priceable date **2005-09-20** (where the exchange fee starts), which covers all three
`must_include_periods`. Prices start 2005-01-03; January to September 2005 would stay unpriced.

## Not sourced, and left out

A temporary SEBI fee cut reported for June 2020 to March 2021. Leaving it out overstates cost.
