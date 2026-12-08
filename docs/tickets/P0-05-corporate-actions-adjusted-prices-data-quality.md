# P0-05: Corporate actions, adjusted prices, data quality

- Phase: 0
- Status: todo
- Depends on: P0-04
- protected: no
- Spec: docs/architecture/system-spec.md §12

## Goal

Prices are adjusted correctly and bad data is caught before any strategy sees it.

## Acceptance criteria

- [ ] `corporate_actions` table (splits, bonuses, dividends) with ex-dates
- [ ] Adjustment factors applied point-in-time (no future actions leak into past prices)
- [ ] Quality checks: missing trading days, zero/negative prices, >40% one-day moves without an action, duplicate rows
- [ ] `uv run qp data check` prints a report and exits non-zero on failure

## Real-data check

- [ ] Known splits (pick 3 real ones) show continuous adjusted series; the check passes on all history.
