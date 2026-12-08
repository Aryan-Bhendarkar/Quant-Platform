# P0-03: Indian cost and tax model

- Phase: 0
- Status: todo
- Depends on: P0-01
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §6, §15; config/validation.yaml

## Goal

Every backtest, paper fill and live fill uses one charges function that matches a real contract note.

## Acceptance criteria

- [ ] `qp.validation.costs.charges(side, qty, price, segment)` returns brokerage, STT, stamp duty, exchange fee, SEBI fee, GST, total
- [ ] Delivery STT 0.1% on buy and sell; stamp duty on buy only; GST on brokerage + exchange + SEBI fees
- [ ] Rates live in a dated table so future rate changes keep old backtests correct
- [ ] `qp.validation.costs.tax(trades)` applies STCG 20% (<=12 months) and LTCG 12.5% above ₹1.25 lakh per FY
- [ ] Hypothesis property tests: charges >= 0, monotonic in quantity, round trip > 0
- [ ] Golden test against 3 worked examples from Angel One's brokerage calculator or contract notes (fixtures)

## Real-data check

- [ ] Matches Angel One's brokerage calculator (or a real contract note) to within ₹0.05 per order.
