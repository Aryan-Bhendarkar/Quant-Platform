# ADR 0025: trials go to an MLflow file store through mlflow-skinny

- Status: accepted
- Date: 2026-12-28

## Context
CLAUDE.md rule 4 wants an MLflow run for every backtest, and the stack is MLflow with a file store
(ADR 0001, 0010). MLflow 3.18 refuses the file store unless `MLFLOW_ALLOW_FILE_STORE=true`, and
sends telemetry unless told not to. CI syncs only the `dev` group.

## Decision
`qp.validation.trials` keeps the file store in `QP_DATA_DIR/mlruns` (experiment `qp-validate`),
sets `MLFLOW_ALLOW_FILE_STORE`, `MLFLOW_DISABLE_TELEMETRY` and `DO_NOT_TRACK` itself, and uses only
the client API. `mlflow-skinny>=3.18,<4` joins the `dev` group; `platform` keeps full `mlflow`.

Two rules of the count and the deflation, both stricter than needed and both ours:

- **Variance floor (house rule, not in Bailey and López de Prado).** The deflated Sharpe ratio uses
  V = max(variance across the recorded trial Sharpe ratios, variance of one Sharpe estimate from
  this many returns). The perturbation runs are near copies, so the paper's V alone would deflate
  almost nothing. The tear sheet shows both variances and both ratios; the gate uses the floored
  one. On the first real run: 0.27 floored, about 0.86 unfloored (both fail 0.95).
- A damaged MLflow store (any experiment or run without a readable `meta.yaml`) stops the run.

## Consequences
No database and no server. The file store gets only fixes upstream, so a future MLflow may remove
it: the `<4` cap holds that back. An install without the `dev` or `platform` group cannot run
`qp validate` (it refuses before computing anything). The CSV ledger, not MLflow, is the record.

## Alternatives considered
- SQLite backend: needs SQLAlchemy and Alembic at run time and changes the chosen store.
- mlflow as a core dependency: every install would carry it for one command.
- Our own run folder: rule 4 names MLflow.
