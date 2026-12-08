# P1-08: Risk engine and kill switch

- Phase: 1
- Status: todo
- Depends on: P1-07
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §6; config/risk_limits.yaml

## Goal

Nothing reaches a broker without passing here.

## Acceptance criteria

- [ ] `qp.risk.gate.check(orders, state) -> approved, trimmed, rejected` with reasons
- [ ] Every rule in `risk_limits.yaml`, each with a test
- [ ] Drawdown ladder and kill switch (all five triggers), state persisted so a restart stays halted
- [ ] Config loader enforces the 24-hour delay using the commit time
- [ ] 100% line and branch coverage for `qp.risk`

## Real-data check

- [ ] The `risk-auditor` agent returns SAFE.
