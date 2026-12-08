---
name: improve-returns
description: Use when asked to improve returns, Sharpe, drawdown, costs or tax of the trading system or one of its strategies.
---

# Improve returns without fooling ourselves

The goal is net return after costs and tax with small drawdowns (ADR 0007). More trials make a good
backtest easier to find by luck, so spend them carefully.

## Before anything

Requires the validation harness (P1-03) and trial ledger (P1-04). Without them, say so and stop:
there is nothing to measure against. Never load holdout data.

## Where to look, in this order

1. **Honesty:** leaks, survivorship, missing costs. Fixing these lowers the backtest and raises the
   real result.
2. **Drawdown:** volatility targeting, position and sector caps, regime gate, disaster stop.
3. **Costs:** turnover, rebalance frequency, no-trade band, order sizes.
4. **Tax:** holding period near twelve months.
5. **Execution:** implementation shortfall between decision close and fill.
6. **Signals:** only now, and only with an economic reason.

Changes to `config/` or `src/qp/risk/` go through `/propose`; do not edit them.

## One change at a time

1. Record the baseline tear sheet.
2. Write the hypothesis and kill criterion first (`/new-strategy` or the template in
   `docs/research/hypotheses/`).
3. Validate once. Judge with the `backtest-verdict` skill.
4. Compare after costs and tax: return, max drawdown, turnover, deflated Sharpe.
5. Keep it only if it clears the kill criterion. Record failures too.

Never promise a return. Report what was measured, over which period, and the trial count.
