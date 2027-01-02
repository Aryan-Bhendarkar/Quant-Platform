# P1-13: Practice stage (rules rewrite, build order step 4)

- Phase: 1
- Status: in-progress
- Depends on: P1-12
- Spec: docs/research/rules-rewrite-2026-12-29.md ("Practice paper", "Build order")

## Goal

A practice paper account that finds bugs in orders, fills, reconciliation and the kill switch, in its
own folder, without a validated strategy. It never counts towards the paper gate or live, except one
kill-switch drill on the frozen code (`kill_switch_tested`). It never runs a candidate strategy on
2025-and-later prices: it replays pre-2025 prices, or trades a fixed dummy basket on live days.

## How to work it

Four pieces, one pull request each, test first. A piece that turns out to need a protected edit
stops and gets a proposal in `docs/proposals/`.

## Acceptance criteria

- [x] Piece 1, account and evening cycle (`pipelines/practice.py`, no `qp.data` import):
      `practice/<name>/` holds the switch, journal, paper broker and a lock, all from one `Account`;
      bad names are refused; `start` is the only way to run a new folder, as a practice switch the
      gate and live read as halted; one evening settles every missed session in order and sends
      orders for the latest only; a rerun sends nothing new; injected falls reach the -15% sell-down
      and the kill; `restart` needs a person and a one-line reason
- [ ] Piece 2, pre-2025 replay and loss injection: sessions from price dates, closes from stored
      official rows, the missing-flag rule of fix 3; prices only through
      `qp.validation.holdout.research_prices`; injected losses that trip each ladder rung; ends
      reconciled
- [ ] Piece 3, live inputs (`Inputs` over real data): an ex-dates reader guarded by
      `require_operational` (in `pipelines/paper.py`, already on the operational list; its
      allowance in `tests/test_holdout.py` grows with it), `unchecked_sessions`, price bands,
      sectors, ATR, and the covariance in which a stuck name keeps its last volatility;
      `SessionData.merged` supplied; anything not loaded is passed as unknown
- [ ] Piece 4, daily run step and commands (`qp run daily`, start, restart, status): a practice
      failure alerts and never fails or delays data collection
- [ ] `scripts\windows\check.ps1` passes on every pull request

## Open owner choices

- The dummy basket: which names, how many, and how often it rebalances.
- The replay window (which pre-2025 years).
- What to block when ex-date coverage is stale: everything, buys only, or the uncovered names.
- The practice folder. Default proposed: `$QP_DATA_DIR/practice/<name>/`.
- Missed evenings: piece 1 settles them all, then builds the orders, so the 5-session catch-up halt
  fires only if `Inputs` reports `pending_sessions` above 5. Piece 4 must say which count it passes.

## Notes for piece 4 (from the piece 1 review)

- `targets` must raise, not return None, when data is missing: None is kept as the evening's decision.
- Targets after a kill must include `LIQUIDBEES: 0`, so the restart build can sell it first.
- Build `Account` only through `account()`.

