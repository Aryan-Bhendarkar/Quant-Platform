# Proposal: make the backtest fill the way paper fills (from P1-09)

`qp.validation` is protected, so nothing here is changed. Compared with `qp.validation.backtest`
on branch `ticket/P1-03` (commit b263a46). Cost per fill is the same: all 544 fills of a 2024
replay, recomputed with the backtest's own `_Book._cost`, matched to the paisa. What differs is
which orders fill and for how many shares.

| # | Difference | Paper (P1-09) | Backtest | Proposed |
|---|---|---|---|---|
| 1 | 2% limit band | A buy whose open is above the limit (a sell below) does not fill | Fills at any open | Model the limit in the backtest (CLAUDE.md rule 10) |
| 2 | Pre-trade gate | Every order passes `qp.risk.gate.check` | No gate | Decide whether the backtest runs the gate; until then the tracking gap includes it |
| 3 | Order on an ex-split day | Expires | Fills the old share count at the new price | Expire it in the backtest too |
| 4 | Split fraction cash | Per holding | Per lot | Leave: below one share's price |
| 5 | Capital-gains tax | Not computed or paid | Paid each April, selling if needed | Report after-tax paper returns separately (P1-10) |
| 6 | Symbol with no EQ row (moved to BE) | Cannot be priced: blocks every buy, cannot be sold | Uses the company's other series | Owner decision, see the P1-09 report |

Item 1 can change results most: on a gap beyond 2% the backtest trades and paper does not,
including exits on a crash open (the disaster stop still fires).
