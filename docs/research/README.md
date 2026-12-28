# Research process

Every idea, human or agent, follows the same path: hypothesis file → plug-in → `qp validate` →
verdict recorded. Nothing else counts as research.

## Rules

1. Write the hypothesis before any test, with an economic reason and a kill criterion.
2. Test only through `uv run qp validate <strategy>`. It logs the trial to MLflow and to
   `trial_ledger.csv`, which the deflated Sharpe ratio uses. A test run any other way is invisible
   to the ledger and therefore not allowed.
3. Never edit or delete ledger rows. Failed trials are data.
4. Never load data on or after `holdout.start` (`config/validation.yaml`). The holdout opens once
   per candidate, at promotion, through `holdout.open_once()`.
5. The weekly agent run has a budget of 5 hypotheses (`research_loop.max_hypotheses_per_week`).

## Files

- `hypotheses/` — one file per idea, from `TEMPLATE.md`
- `trial_ledger.csv` — every trial ever run (protected; written only by `qp validate`). A run
  writes a `started` row per batch of backtests before making them (`trials` says how many) and then
  a `completed` or `crashed` row with the results. The trial count is the sum of `trials`; runs the
  shared MLflow store holds and this file does not are added. `backfill` rows are runs made before
  the ledger or outside `qp validate`.
- `tear_sheets/` — HTML and JSON tear sheets, named by `run_id`
- `paper/` — drafts for the research paper
