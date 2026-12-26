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
- Real data, v1 (2005-01-03..2024-12-31): 72,035,503 rows, 3,697 EQ symbols, 16 s, no duplicate
  (symbol, date, feature_name). Replaced by v2 below.

## Review fixes (PR #35), feature version v2

- **BE/BZ days.** v1 kept only EQ rows, so days a share traded in BE or BZ vanished and "12 months"
  stretched over them. Windows now run on EQ + BE + BZ; only EQ days give rows. The split and bonus
  adjustment works per company and date whatever the series (factors are equal with and without
  BE/BZ rows, 0 differences), and `research_prices` returns every stored series.
- **Missing sessions.** A window of n sessions is null if it spans more than n // 20 (at least 1)
  sessions without a row: 1 for 1 month, ADV and 20-day vol; 3 for 3 months and 60-day vol; 6 for
  6 months; 10 for the 200-day average; 12 for 12 months. The 5% is a choice, not fitted. The
  session list is every date in the store, so a session missing for the whole market is not seen.
  Two gold-ETF Sunday sessions (2010-05-16, 2012-11-11) use up one allowed session for every share.
- **Unexplained jumps.** A price window is null if it crosses a one-day adjusted move over 40% that
  is within 5% of a clean split or bonus ratio (WIPRO 2005-08-22). ADV is kept (rupees traded). The
  `inferred` rows themselves are not used: that status needs the next day's close (a jump that
  reverses is spared), which would leak. The same-day rule catches all 547 `inferred` jumps and 358
  that reversed the next day. Cost: a real one-day halving or doubling is nulled as well. Jumps
  that are no clean ratio (demergers, rights) are NOT caught.
- **Version.** `v1` -> `v2`. `FeatureView.open` refuses a table of another version, so the v1 table
  in the data folder must be rebuilt with `qp features build` before anything reads it.
- **Renames.** `qp features build` stops with exit 1 if `symbol_history.parquet` is missing or empty.
  End-to-end rename tests cover the build and the command.
- **Swap.** If moving the new table in fails, the old one is put back; if the process is killed
  between the two renames, the next build puts it back first.
- **`latest()`** takes an optional `max_age`. Without it a value may be years old, and an absent
  value (gap, jump, share left EQ) is answered with the last one before it.

v2 on real data (2005-01-03..2024-12-31, built in a temporary folder, 4 threads): 69,678,831 rows,
3,697 symbols, 36-40 s, no duplicates. Peak memory 3.2-3.9 GB (v1 on the same run: 28 s, 3.1 GB),
above the 2 GB budget of the daily run: this full build must not become a daily step as it is.

| Feature | v1 rows | v2 rows | Value changed | Dropped | Added |
|---|---|---|---|---|---|
| ret_1m | 6,806,734 | 6,623,229 | 138,686 | 188,763 | 5,258 |
| ret_12m | 6,139,483 | 5,898,809 | 856,388 | 286,329 | 45,655 |
| vol_20d | 6,809,779 | 6,631,331 | 134,350 | 183,570 | 5,122 |
| ma200_dist | 6,287,256 | 6,055,216 | 763,144 | 269,373 | 37,333 |
| adv_20d | 6,812,824 | 6,643,060 | 129,045 | 174,758 | 4,994 |

**NIFTYBEES has no price features over its unapplied 10:1 split of 2019-12-19:** no 200-day average
distance until 2020-10-05 and no 12-month return until 2020-12-18, so the index trend filter is
blind in the March 2020 fall. v1 gave wrong values there (about -90%), not better ones. The cure is
to confirm and apply that action, not to relax the rule.

The median change of a changed ret_12m is 0.21. Among each day's 200 most traded shares, 3,782 of
901,988 ret_12m rows are dropped. Checks: 93,643 values recomputed by a separate plain-Python
script, 0 mismatches; a build on prices cut at 2013-08-30 equals the full build on all 24,165,065
rows up to that day.
