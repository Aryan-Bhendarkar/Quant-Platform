# P1-08: Risk engine and kill switch

- Phase: 1
- Status: review
- Depends on: P1-07
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §6; config/risk_limits.yaml

## Goal

Nothing reaches a broker without passing here.

## Acceptance criteria

- [x] `qp.risk.gate.check(orders, state) -> approved, trimmed, rejected` with reasons
- [x] Every rule in `risk_limits.yaml`, each with a test
- [x] Drawdown ladder and kill switch (all five triggers), state persisted so a restart stays halted
- [x] Config loader enforces the 24-hour delay using the commit time
- [x] 100% line and branch coverage for `qp.risk`

## Real-data check

- [x] The `risk-auditor` agent returns SAFE. (Opus review, 2026-12-28, head a615d9e; covers `qp.risk`, not the order wiring.)

## Result (2026-12-28)

`qp.risk`: `config.load()`, `gate.check()`, `killswitch`. Tests in `tests/risk/`; 100% line and branch
coverage. Nothing calls it yet: P1-09 must send every order through `check` and call `may_send`,
`disaster_stop_for`, `KillSwitch.observe` and `fire_plan`.

- The no-trade band and tax-aware hold are not gate checks: they stay in `qp.decision.portfolio`.
- `qp.decision` still reads `risk_limits.yaml` directly, without the 24-hour delay (follow-up).
- With no sector data, no share or index-ETF buy passes (`unknown_sector`).
