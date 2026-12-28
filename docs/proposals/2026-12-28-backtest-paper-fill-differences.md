# Proposal: one limit-order rule for backtest and paper (from P1-09)

`qp.validation` is protected, so nothing there is changed. Compared with `qp.validation.backtest`
on branch `ticket/P1-04-trial-ledger` (commit cc890f5, not merged).

Paper now follows the backtest's limit rule: fill at the open if it is inside the 2% limit, else at
the limit if the day's range reaches it, else expire; on a split day the limit is put in the new
shares and the quantity is unchanged. The rule is in `qp.decision.limits` (outside the protected
zone).

**Proposed:** `_Book._limit_fill` calls `qp.decision.limits` (`band_limit` on the `Decimal` close,
then `limit_fill`). Until then the two copies can disagree at the exact edge of the band, because
the backtest computes the limit in floats: in 200,000 random bars crowded around the edge, 63
differed. 56 were a low or high exactly touching the limit (one side fills, the other expires); 7
were a fill price 0.0001 apart.

## What still differs

| Difference | Paper | Backtest |
|---|---|---|
| Pre-trade gate | Every order passes `qp.risk.gate.check` | No gate |
| Split fraction cash | Per holding | Per lot |
| Capital-gains tax | Not computed or paid | Paid each April, selling if needed |
| Symbol with no EQ row (moved to BE) | Cannot be priced: blocks every buy, cannot be sold | Uses the company's other series |

A live adapter must round the limit to the exchange tick before sending; paper does not round, to
match the backtest.
