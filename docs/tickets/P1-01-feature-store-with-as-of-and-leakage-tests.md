# P1-01: Feature store with as_of and leakage tests

- Phase: 1
- Status: todo
- Depends on: P0-05, P0-06
- protected: no
- Spec: docs/architecture/system-spec.md §3, §12

## Goal

Features are computed once, stored with the time they were known, and can't leak.

## Acceptance criteria

- [ ] `features` Parquet table: symbol, date, feature_name, value, version, as_of
- [ ] Initial features: 1/3/6/12-month returns (skip-month variants), 20/60-day realized vol, 200-day MA distance, ADV
- [ ] `FeatureView.at(asof)` only returns rows with `as_of <= asof`
- [ ] Leakage test: shifting features one day forward must not improve a reference backtest; `make test-leakage` runs it

## Real-data check

- [ ] Features for all history build in under 10 minutes on the laptop.
