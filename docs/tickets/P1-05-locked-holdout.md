# P1-05: Locked holdout

- Phase: 1
- Status: review
- Depends on: P1-04
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §13; CLAUDE.md rule 5

## Goal

Recent data stays unseen until a candidate is ready for promotion.

## Acceptance criteria

- [x] Data loaders refuse dates on or after `holdout.start` unless called from `holdout.open_once()`
      (price, feature, benchmark, news and membership loaders, `daily_symbols` and
      `close_verification`. Not covered: reading files by path, raw-file parsers such as
      `read_nse_files` and `bhavcopy.parse`, risk flags, ADR 0026)
- [x] `open_once(strategy)` runs the frozen strategy on the holdout once and records it in the ledger; a second call for the same strategy version fails
- [x] Tests prove research loaders cannot read holdout rows

## Real-data check

- [x] Attempting to load holdout data from a notebook raises an error.
