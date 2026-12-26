# P1-02: Strategy interface and index trend filter

- Phase: 1
- Status: code done; real-data check open (NIFTYBEES 2019 unit split not applied)
- Depends on: P1-01
- protected: no
- Spec: docs/architecture/system-spec.md §4

## Goal

The first strategy, on the interface every later strategy uses.

## Acceptance criteria

- [x] `qp.strategies.base.Strategy` protocol as in the spec
- [x] `index_trend_filter` reads params from `config/strategies.yaml`
- [x] Unit tests on synthetic prices (known crossing dates give known signals)

## Real-data check

- [ ] Signals for 2005–2024 plotted in a notebook; switches line up with visible trend changes.

## Result (2026-12-22)

The trend is read from NIFTYBEES' stored features (`ma200_dist`, `ret_12m`), through `FeatureView`.
Risk on if either is above zero.

Real-data check: NOT passed. No notebook or plot; switch dates as text, from the signal at the last
session of each week, 2005-2024. The first signal is 2006-01-06 (12-month warm-up).

Two windows are wrong in the stored data (checked per session against the split applied in memory):

- Signal: wrong within sessions 2019-12-19..2020-10-01 (111 sessions differ, not all in the window).
- Stored `ma200_dist` / `ret_12m`: wrong on sessions 2019-12-19..2020-12-18 (252 sessions).

Weekly switch dates as stored, before the review fix below (2019-12-20 OFF and 2020-10-09 ON are wrong):

2006-01-06 ON, 2008-06-27 OFF, 2008-08-08 ON, 2008-09-05 OFF, 2009-04-24 ON, 2011-08-05 OFF,
2012-02-03 ON, 2012-05-04 OFF, 2012-06-15 ON, 2012-07-27 OFF, 2012-08-03 ON, 2015-09-04 OFF,
2015-10-09 ON, 2015-11-06 OFF, 2016-04-22 ON, 2016-05-06 OFF, 2016-05-27 ON, 2019-08-16 OFF,
2019-09-20 ON, 2019-12-20 OFF, 2020-10-09 ON, 2022-06-17 OFF, 2022-06-24 ON, 2023-03-24 OFF,
2023-03-31 ON

Cause: the NIFTYBEES 10:1 unit split of 2019-12-19 is only `inferred` (kind `split_or_bonus`) in
`reference/corporate_actions.parquet`, so it is not applied and the features show a 90% fall.
With it applied as a `split` in memory only (nothing written), 2019-12-20 OFF and 2020-10-09 ON
become 2020-03-13 OFF and 2020-07-17 ON; all other dates are the same.

To close: record the split as an applied `split` action (changing `status` alone is not enough:
`split_or_bonus` is not a factor kind), run `qp features build`, rerun the dates, and have the
owner check them against a chart.

Review fix (2026-12-26): the strategy gives no view while a one-day move of either ETF beyond 0.30
in log terms (-26% / +35%) is inside the signal's window, or when a feature value is not finite.
The jump is derived from the stored `ret_1m` through `FeatureView`, so it is point in time and
clears once the split is applied and the features are rebuilt. Feature v2 leaves the price features
out over a clean split-like jump and over missing sessions, so a hole in `ret_1m` counts as a jump,
and the trend must be from the newest stored session. On v2 features (built outside `qp-data`), every
session 2005-2024: no view on the 252 sessions 2019-12-19..2020-12-18, all other sessions unchanged, and no
remaining view differs from the one with the split applied in memory. This stops the false signal;
it does not close the real-data check. Not caught: a bonus of 1:3 or smaller.

Limits: the store holds only the 200-day average, so `ma_days` other than 200 is refused. The
parameter-perturbation gate (±20%) needs more windows. Returns are price returns.
