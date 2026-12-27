# P0-15: Liquidity universe and the SURVIVOR_ONLY stamp

- Phase: 0
- Status: review (partial)
- Depends on: P0-11, P0-13
- protected: no
- Spec: ADR 0014 §6, §7

## Goal

A point-in-time universe that never needs today's index lists, and a hard stop on survivor-only backtests.

## Acceptance criteria

- [x] `liquid(n=200, asof)` (module `qp.data.liquidity_universe`, because `qp.data.universe` is already the membership function): top n by 6-month median traded value among EQ securities listed at `asof`, rebuilt monthly (`build_table`), stored with `asof` and `as_of`. Verified by tests and a real-data run. 2026-12-27: `qp data liquid-universe` writes `reference/liquid_universe.parquet` (only month-ends before the holdout; a rerun gives the same table). Run on a copy of the real data: 47,200 rows, 236 month-ends 2005-05-31 to 2024-12-31, 200 each, coverage `full`, about 20 s. **The file is not yet written into `qp-data`**: run the command. A review of this change followed on 2026-12-27; the real-data figures are from the builder's run.
- [ ] Cross-check against official Nifty 200 membership from `marketcalls/india-index-pit-universe` (2015 onward) and NSE press releases: overlap reported per year. PARTIAL: `cross_check()` reports overlap per year against NIFTY_50/100/500 (the table holds no NIFTY_200); 2025-2026 are holdout-locked; press releases not imported.
- [ ] Every dataset and backtest carries `coverage = full | survivor_only`; the backtest gate refuses `survivor_only` (proposal for the protected validation code if needed). PARTIAL: `qp.coverage` (type, `require_full`) and the stamp on the universe exist; the gate change is in `docs/proposals/2026-12-21-survivor-only-gate.md`, not applied.
- [ ] P0-06 is reduced to importing the marketcalls lists and press releases for this cross-check

## Real-data check

- [ ] Universe overlap with official Nifty 200 is reported for 2015–2026, and a survivor-only backtest is refused with a clear message.
