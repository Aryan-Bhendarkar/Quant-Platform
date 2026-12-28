# Proposal: findings of the P0-20 hand reconciliation

- Date: 2026-12-28
- From: P0-20 (`docs/research/p0-20-cost-reconciliation-2026-12-28.md`)
- Touches: `config/costs.yaml` (protected) only if the owner asks for it. Nothing was edited.
- Status: open (owner decision)

## 1. Transaction charge concession not modelled (known)

From 2020-08-01 to 2023-03-31 NSE charged less for "EQ" stocks outside Nifty 50 and Next 50 and
not under Graded Surveillance. In 2022 the first slab was Rs 2.75 per lakh against the model's
Rs 3.45 (FA/50832, FA/51855, FA/53913). On a Rs 1.85 lakh round trip the model charges about
Rs 2.99 (0.08 bps of two-sided turnover) too much.

**Recommendation: no change.** It errs toward higher cost, is small, and modelling it needs
point-in-time Nifty 50, Next 50 and surveillance membership inside the cost function.

Diff: none. Risk of leaving it: a slightly pessimistic backtest. Test: the pinned 2022 round trip
in `tests/test_costs.py` stays as it is (a Nifty 50 stock).

## 2. Current-regime lines with no saved document for 2020 and 2022

GST 18% and the central stamp duty of 0.015% on delivery buys (from 2020-07-01) have no file under
`QP_DATA_DIR/raw/`. No value is known to be wrong. **Ask:** if the owner wants these reconciled,
save the official notifications by hand (the Indian Stamp Act amendment in force 2020-07-01 and
the GST rate notification for brokers' services), or provide a contract note from 2020 or later.

Diff: none until the documents are read. Test: the pinned round trips in `tests/test_costs.py`.
