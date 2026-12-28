# P1-10: `qp` command-line tool

- Phase: 1
- Status: review
- Depends on: P1-03
- protected: no
- Spec: docs/architecture/system-spec.md §8

## Goal

One entry point for humans, the daily run and the research agent.

## Acceptance criteria

- [ ] Commands: `data update`, `data check`, `validate`, `backtest`, `report daily`, `kill`, `status`
- [x] Clear errors, non-zero exit codes on failure, `--help` on every command
- [ ] `report daily` and `status` mark every price-based figure (positions, P&L, signals) that rests
      on a close `qp.data.nse_mcp.close_verification` does not verify, and say when the latest
      sessions were only partly verified or suspect (ADR 0024)

## Open after the first build (2026-12-28)

- Commands: all seven exist. `backtest` refuses until the trial ledger (P1-04) is in the checkout,
  then runs the same logged harness as `validate`.
- ADR 0024 marking: `status` and `report daily` show the close verification of the last five
  sessions and every suspect session. Positions, P&L and signals are not recorded yet (P1-09), so
  they are shown as not available; whoever adds them must mark them.
- Real-data check: run on Windows against a temporary data folder only; Linux runs in CI on the PR.
- The kill switch state lives directly in `QP_DATA_DIR`; P1-09 must use the same folder.

## Real-data check

- [ ] Every command runs from a fresh PowerShell window and on Linux CI.
