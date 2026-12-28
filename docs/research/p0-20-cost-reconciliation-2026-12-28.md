# P0-20: hand reconciliation of one trade in each gate window (2026-12-28)

**Result.** Every line that has a circular or statute behind it agrees with the model to the paisa,
for the trade below. Several lines have no such document and are **not** reconciled. No contract
note was available.

## PR #18 did not record the 2022 reconciliation

The P0-16 ticket said 2022 was reconciled by hand in PR #18. The PR body (`gh pr view 18`) has a
"Real-data check" table of model output for 2008-01-02, 2020-03-23 and 2022-03-15, with no
arithmetic and no circular against any line. 2022 is therefore redone here.

## The trade

150 shares, bought at Rs 1,234.00 (turnover **B = 185,100.00**) and sold at Rs 1,180.50
(turnover **S = 177,075.00**), NSE delivery. For 2022 it is taken to be a Nifty 50 stock (see
"Difference found"). The DP charge is once per ISIN on the sell day. Each line is rounded half up
to paisa; GST is 18% of the unrounded brokerage + exchange + SEBI + IPFT.

## Sources read

Files under `QP_DATA_DIR/raw/`, opened and read for this check. SHA-256 in
`p0-16-rate-sources-2026-12-13.md` and `nse/manifest_nse.csv`.

| Line | 2008-10 | 2020-03 | 2022-03 |
| --- | --- | --- | --- |
| STT | F&A/7526: 0.125% purchaser and seller from 2006-06-01; FATAX/20990 shows it ran to 2012-06-30 | FATAX/20990: 0.1% each from 2012-07-01 | FATAX/20990; FATAX/56235 (2023) shows delivery still 0.1% |
| Exchange | F&A/6665: Rs 3.50 per lakh from 2005-10-01; F&A/13028 confirms it ran to 2009 | F&A/13028: first slab Rs 3.25 from 2009-10-01; FA/46730 quotes it as existing | FA/46730: Rs 3.45 from 2021-01-01; FA/56129 quotes it as existing |
| IPFT | F&A/8337: Re 1 per Rs 100 crore from 2006-12-01 | same; FA/56129 quotes Rs 0.01 per crore as existing | same |
| SEBI fee | **assumed** 0.01% (ADR 0019) | SEBI/LAD-NRO/GN/2019/03 (CSE notice): Rs 10 per crore from 2019-04-01 | same |
| Stamp duty | Karnataka Act 1957 Art. 37(b) (PRS compilation; the substitution that inserted it is not dated there): Re 1 per Rs 10,000 or part | Act 17 of 2017 (Indian Kanoon): 30 paise per Rs 10,000 or part | **no document held** for the central 0.015% on buy |
| GST / service tax | **assumed** 18% | **no document held** | **no document held** |
| Brokerage, DP | **assumed** (Angel One's later schedule carried back) | Angel One pricing; no circular | same |

The stamp duty texts are non-official compilations, not the Gazette, and nothing read covers
January to June 2020.

## 2008: buy 2008-10-20, sell 2008-10-24

| Line | Buy (B = 185,100) | Rs | Sell (S = 177,075) | Rs |
| --- | --- | --- | --- | --- |
| Brokerage (assumed) | min(20, 0.1% x B = 185.10) | 20.00 | min(20, 177.075) | 20.00 |
| STT | B x 0.00125 = 231.375 | 231.38 | S x 0.00125 = 221.34375 | 221.34 |
| Stamp | ceil(18.51) = 19 x Re 1 | 19.00 | ceil(17.7075) = 18 x Re 1 | 18.00 |
| Exchange | 1.851 lakh x 3.50 = 6.4785 | 6.48 | 1.77075 x 3.50 = 6.197625 | 6.20 |
| SEBI (assumed) | B x 0.0001 = 18.51 | 18.51 | S x 0.0001 = 17.7075 | 17.71 |
| IPFT | B x 1e-9 = 0.000185 | 0.00 | 0.000177 | 0.00 |
| Service tax (assumed) | 0.18 x 44.988685 = 8.09796 | 8.10 | 0.18 x 43.905302 = 7.90295 | 7.90 |
| **Total** | | **303.47** | | **291.15** |

DP (assumed): 20.00 + 3.60 = 23.60. **Round trip 303.47 + 291.15 + 23.60 = 618.22.**

## 2020: buy 2020-03-23, sell 2020-03-27

| Line | Buy | Rs | Sell | Rs |
| --- | --- | --- | --- | --- |
| Brokerage | min(20, 185.10) | 20.00 | min(20, 177.075) | 20.00 |
| STT | B x 0.001 = 185.10 | 185.10 | S x 0.001 = 177.075 | 177.08 |
| Stamp | 19 x 0.30 | 5.70 | 18 x 0.30 | 5.40 |
| Exchange | 1.851 x 3.25 = 6.01575 | 6.02 | 1.77075 x 3.25 = 5.7549375 | 5.75 |
| SEBI | B / 1e7 x 10 = 0.1851 | 0.19 | 0.177075 | 0.18 |
| IPFT | 0.000185 | 0.00 | 0.000177 | 0.00 |
| GST | 0.18 x 26.201035 = 4.71619 | 4.72 | 0.18 x 25.932190 = 4.66779 | 4.67 |
| **Total** | | **221.73** | | **213.08** |

DP: 23.60. **Round trip 221.73 + 213.08 + 23.60 = 458.41.**

## 2022: buy 2022-03-15, sell 2022-03-21

| Line | Buy | Rs | Sell | Rs |
| --- | --- | --- | --- | --- |
| Brokerage | 20.00 | 20.00 | 20.00 | 20.00 |
| STT | B x 0.001 | 185.10 | S x 0.001 = 177.075 | 177.08 |
| Stamp (buy only) | B x 0.00015 = 27.765 | 27.77 | nil | 0.00 |
| Exchange | 1.851 x 3.45 = 6.38595 | 6.39 | 1.77075 x 3.45 = 6.1090875 | 6.11 |
| SEBI | 0.1851 | 0.19 | 0.177075 | 0.18 |
| IPFT | 0.000185 | 0.00 | 0.000177 | 0.00 |
| GST | 0.18 x 26.571235 = 4.78282 | 4.78 | 0.18 x 26.286340 = 4.73154 | 4.73 |
| **Total** | | **244.23** | | **208.10** |

DP: 23.60. **Round trip 244.23 + 208.10 + 23.60 = 475.93.**

The three round trips are pinned in `tests/test_costs.py`
(`test_gate_window_round_trip_matches_the_hand_arithmetic`).

## What is not reconciled

- **Assumed, so there is nothing to reconcile with:** 2008 brokerage, SEBI fee, service tax and DP
  charge. In the 2008 round trip the assumed lines are 40.00 + 36.22 + 16.00 + 23.60 =
  **115.82 of 618.22 (19%)**. The SEBI fee alone (36.22) is charged at 100 times the 2020 rate.
- **No document held:** GST 18% (2020, 2022), the central stamp duty of 0.015% (2022), brokerage
  and DP charge (2020, 2022). The model's current-regime values for these were seen only on Angel
  One's calculator on 2026-12-12, which says nothing about 2020 or 2022.
- **Contract note:** none. Both contract-note criteria stay open.

## Difference found

NSE charged less than the model for "EQ" stocks **outside Nifty 50 and Nifty Next 50** (and not
under Graded Surveillance) throughout 2022: Rs 2.75 per lakh in the first slab, against Rs 3.45.
Read in FA/50832 (to 2022-03-31), FA/51855 (2022-04-01 to 09-30) and FA/53913 (2022-10-01 to
2023-03-31). FA/50832 and FA/53913 have no text layer and were read as page images. For the trade
above, had it been such a stock: buy 1.851 x 2.75 = 5.09 against 6.39, sell 4.87 against 6.11;
with GST, **Rs 2.99 too high on the round trip**. This is the deliberate simplification already
written in `config/costs.yaml` and errs toward higher cost. See
`docs/proposals/2026-12-28-cost-reconciliation-findings.md`.

The 2020 window (February to June) is before the first such concession read (FA/45147, from
2020-08-01). A temporary SEBI fee reduction reported from June 2020 is noted in `costs.yaml` as
not modelled; no official source is held, and the March trade is not affected.
