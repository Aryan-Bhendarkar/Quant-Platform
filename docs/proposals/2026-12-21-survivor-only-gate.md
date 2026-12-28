# Proposal: the backtest gate refuses survivor-only data

- Date: 2026-12-21
- Status: partly applied in P1-03 (ticket P0-15, ADR 0014 section 6): item 1 and the tests of item
  4, except the ledger row and MLflow run. Item 2 (ledger column, MLflow) goes with P1-04, at the
  marked place in `qp.validation.validate.validate`. Item 3 (`open_once`) goes with P1-05.
  Item 2 and the rest of item 4 applied in P1-04 (2026-12-28). Item 3 applied in P1-05
  (2026-12-28).
- Touches: `src/qp/validation/` (protected); `config/validation.yaml` is not touched

## Problem

A backtest on prices that hold only companies that survived to today overstates returns, because
every company that failed or was delisted is missing (CLAUDE.md rule 2). Nothing in the
validation package stops such a run today. P0-15 adds the stamp (`qp.coverage`), but the
refusal itself belongs inside the gate, which is protected and which I may not edit.

## What exists now (not protected)

- `qp.coverage.Coverage` (`full` | `survivor_only`), `SurvivorOnlyError` and
  `require_full(coverage, what)`. It raises for `survivor_only` and also for any unknown or
  missing value, so an unstamped dataset is treated as survivor-only.
- `qp.data.liquidity_universe.liquid()` and `build_table()` return/store a `coverage` value.
  `store_coverage(data_dir)` is `full` only when the six delisted names of ADR 0014 section 3
  (SATYAMCOMP, RANBAXY, HDFC, ANDHRABANK, SYNDIBANK, ORIENTBANK) are in the store and stopped
  trading at least 30 days before the data ends. This is a weak, name-based test: it shows
  delisted names are present, not that every delisting is.

## Change needed

1. In the backtest entry point that receives the universe and prices (the function every
   backtest and walk-forward fold goes through), add a required argument `coverage` and call
   `require_full(coverage, "<experiment name>")` before any return is computed. There is no
   default value: a caller that forgets the stamp must fail, not pass.
2. Record `coverage` in the MLflow run and as a column in the trial ledger row. This is a new
   column; existing rows are not edited (append-only rule). Old rows read as blank, and blank
   means not stamped.
3. The holdout opener (`open_once`) calls `require_full` too: a holdout opened on survivor-only
   data would burn the one look.
4. Tests, written first, in `tests/test_validation_*.py`:
   - a `survivor_only` backtest raises `SurvivorOnlyError` with a message naming the experiment,
     and writes no ledger row and no MLflow run;
   - a missing, empty or unknown stamp raises the same error;
   - a `full` backtest runs unchanged (the golden regression stays identical);
   - leakage: the stamp does not change any return number.

## Acceptance

The ticket's real-data check passes when a backtest started on a `survivor_only` store is refused
with the message of `require_full`, and the same backtest on a `full` store runs.

## Alternatives considered

- Refuse in the data loader only: a caller could bypass the loader, so the gate must check too.
- Default the argument to `full`: this silently passes unstamped data, the exact failure the
  stamp exists to prevent.
