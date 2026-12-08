# P1-02: Strategy interface and index trend filter

- Phase: 1
- Status: todo
- Depends on: P1-01
- protected: no
- Spec: docs/architecture/system-spec.md §4

## Goal

The first strategy, on the interface every later strategy uses.

## Acceptance criteria

- [ ] `qp.strategies.base.Strategy` protocol as in the spec
- [ ] `index_trend_filter` reads params from `config/strategies.yaml`
- [ ] Unit tests on synthetic prices (known crossing dates give known signals)

## Real-data check

- [ ] Signals for 2005–2024 plotted in a notebook; switches line up with visible trend changes.
