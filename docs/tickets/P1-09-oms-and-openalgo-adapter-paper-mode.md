# P1-09: OMS and OpenAlgo adapter (paper mode)

- Phase: 1
- Status: review
- Depends on: P1-08
- protected: no
- Spec: docs/architecture/system-spec.md §3, §6; ADR 0003

## Goal

Orders flow through one path; for now only to the paper adapter.

## Acceptance criteria

- [x] Day-end settlement calls `qp.validation.costs.settlement_charges(sell_isins, on_date)` with
      the count of **distinct ISINs** sold that day, not the number of sell orders. Two sells of
      one scrip on one day must be charged once (ADR 0015 §5). `settlement_charges` cannot enforce
      this — it only sees the count — so the aggregation needs its own test here: feed two fills on
      one ISIN plus one on another and assert the charge is ₹47.20, not ₹70.80. A spurious DP
      charge is ₹23.60, about 0.5% of a ₹5,000 position
- [x] Paper fills apply slippage from `config/validation.yaml` as well as `charges()`, so paper and
      backtest cost the same trade identically (ADR 0015 §7)

- [ ] Unverified closes never pass silently (ADR 0024): before an order is created, a paper fill is
      booked or P&L is computed, `qp.data.nse_mcp.close_verification(data_dir, session, symbols)` is
      asked for every symbol and session whose stored close is used. An unverified symbol gets no
      new order (refused, with its reason); a paper fill or P&L figure that rests on one is refused
      or carries an "unverified" flag into the report and alert. Tests: a broker-only close, a
      `suspect` session, a missing close. The pipeline calls it and passes the result in
      (`qp.execution` may not import `qp.data`). Do not gate on `needs=("nse_check",)`: that step
      is `degraded` on ordinary evenings. Today nothing calls the accessor. It has no as-of (it
      reads what is known now), so it is for live gating only: never use it in a backtest or to
      replay past decisions
- [x] `GateState.open_orders` holds ordinary resting orders only: broker-side GTT disaster stops are
      excluded (listed as pending sells they would block the exit of their position). Test it
- [x] Idempotent client order IDs; retries cannot double-send
- [x] Limit orders within the price band; algo tag field carried on every order
- [x] Adapters: `PaperAdapter` (next-open fills with slippage + `costs.charges`; disaster stop triggers on the day's low, fills at the stop or at the open on a gap) and `OpenAlgoAdapter` (disabled unless mode is live)
- [x] Implementation shortfall (decision close vs fill price) recorded for every order
- [x] End-of-day reconciliation of ledger vs adapter positions

- [x] Fills pass the instrument type to `charges()` (`etf_instrument()` for ETFs), and any report
      built on an assumed rate says so (ADR 0019).

## Real-data check

- [x] A simulated month of rebalances reconciles to the rupee.

## As built (2026-12-28)

- The unverified-close criterion stays open. The OMS refuses and flags as written, and
  `pipelines.paper.close_check` asks the accessor, but (a) the daily run does not call it yet
  (phase 2), and (b) only the close of the decision or fill session is checked, not the older
  closes inside the ATR and covariance windows.
- `OpenAlgoAdapter` refuses in every mode: OpenAlgo is not installed and the repo has none of its
  documentation. Building it is parked.
- Nothing is wired into `qp run daily`.
- The real-data month used made-up sectors, no surveillance flags and a placeholder signal. It
  checks the plumbing, not a strategy.

