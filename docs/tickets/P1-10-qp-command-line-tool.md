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

## Real-data check

- [ ] Every command runs from a fresh PowerShell window and on Linux CI.
