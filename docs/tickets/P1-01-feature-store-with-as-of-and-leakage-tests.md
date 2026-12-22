# P1-01: Feature store with as_of and leakage tests

- Phase: 1
- Status: review
- Depends on: P0-05, P0-06
- protected: no
- Spec: docs/architecture/system-spec.md §3, §12

## Goal

Features are computed once, stored with the time they were known, and can't leak.

## Acceptance criteria

- [x] `features` Parquet table: symbol, date, feature_name, value, version, as_of
- [x] Initial features: 1/3/6/12-month returns (skip-month variants), 20/60-day realized vol, 200-day MA distance, ADV
- [x] `FeatureView.at(asof)` only returns rows with `as_of <= asof`
- [x] Leakage test: shifting features one day forward must not improve a reference backtest; `make test-leakage` runs it

## Real-data check

- [x] Features for all history build in under 10 minutes on the laptop.

## Notes (implementation)

- `src/qp/features/{compute,store,build}.py`; `qp features build`. Convention: `as_of` = date D at
  16:30 IST (UTC timestamp); `FeatureView.at(date)` = 00:00 IST of that date (previous close in).
- Only scale-free features are stored (returns, vol, MA distance); ADV uses unadjusted `turnover`.
- Returns are PRICE returns by choice: splits and bonuses adjusted, dividends excluded.
- Windows run on the company key (`adjusted_prices(..., keep_key=True)`), so a renamed company's
  features continue across the rename; `symbol` is the label of the day. One row per (company,
  date) is kept if a company holds two symbols at once. The build writes to a staging folder and
  swaps it in, so a crash leaves the previous table.
- Real data (2005-01-03..2024-12-31): 72,035,503 rows, 3,697 EQ symbols, 16 s, no duplicate
  (symbol, date, feature_name).
