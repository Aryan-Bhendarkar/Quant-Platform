---
name: backtest-verdict
description: Use when reading a backtest or tear sheet in this project, or before believing, reporting or promoting any strategy result.
---

# Backtest verdict

Assume the result is wrong until each line below is answered. Read thresholds from
`config/validation.yaml` (read only); never quote them from memory.

## 1. Is it admissible?

- Produced by `uv run qp validate` (ticket P1-03 onward) and present in the trial ledger.
- Costs, slippage and tax on. Next-open fills. Point-in-time universe.
- No data on or after `holdout.start`.
- Disaster stop, no-trade band and tax-aware holds included once they exist (ADR 0007).

If any is no, stop: there is no result.

## 2. Gates

Report every `backtest_gate` value beside its threshold, including history length and the required
stress periods. A missing number is a fail.

## 3. Suspicion

- Sharpe above 1.5 on daily equities: look for a leak before anything else (spec §16).
- How much return comes from one year, one sector or a few stocks?
- Turnover, and the result with costs doubled.
- Does it survive the parameter perturbation, or only one lucky setting?
- Drawdown length and recovery, not only depth.
- Is it just market exposure? Compare with Nifty 50 TRI and Nifty 200 Momentum 30 TRI.
- Capacity: could the live capital limit trade these names at these weights?

## 4. Report

A short table, then one of PASS, FAIL or CANNOT TELL, the trial count, and what would change the
verdict. Do not rerun with new parameters to turn a FAIL into a PASS.
