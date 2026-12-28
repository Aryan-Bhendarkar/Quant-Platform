# Proposal: one limit-order rule for backtest and paper (from P1-09)

Paper follows the backtest's limit rule: fill at the open if it is inside the 2% limit, else at the
limit if the day's range reaches it, else expire; on a split day the limit is put in the new shares
and the quantity is unchanged. Both now decide this with `qp.decision.limits.limit_fill`.

**Follow-up (not done):** the two still compute the limit itself differently. Paper takes
`band_limit` on the `Decimal` close; `_Book._limit_fill` computes it in floats. At the exact edge of
the band they can disagree: in 200,000 random bars crowded around the edge, 63 differed (56 a low or
high exactly touching the limit, 7 a fill price 0.0001 apart). Making the backtest use `band_limit`
would move those cases, so it changes backtest results and was left out of P1-09.

## What still differs

| Difference | Paper | Backtest |
|---|---|---|
| Pre-trade gate | Every order passes `qp.risk.gate.check` | No gate |
| Split fraction cash | Per holding | Per lot |
| Capital-gains tax | Not computed or paid | Paid each April, selling if needed |
| Symbol with no EQ row (moved to BE) | Cannot be priced: blocks every buy, cannot be sold | Uses the company's other series |

A live adapter must round the limit to the exchange tick before sending; paper does not round, to
match the backtest.
