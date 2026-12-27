# P1-10: `qp` command-line tool

- Phase: 1
- Status: todo
- Depends on: P1-03
- protected: no
- Spec: docs/architecture/system-spec.md §8

## Goal

One entry point for humans, the daily run and the research agent.

## Acceptance criteria

- [ ] Commands: `data update`, `data check`, `validate`, `backtest`, `report daily`, `kill`, `status`
- [ ] Clear errors, non-zero exit codes on failure, `--help` on every command
- [ ] `report daily` and `status` mark every price-based figure (positions, P&L, signals) that rests
      on a close `qp.data.nse_mcp.close_verification` does not verify, and say when the latest
      sessions were only partly verified or suspect (ADR 0024)

## Real-data check

- [ ] Every command runs from a fresh PowerShell window and on Linux CI.
