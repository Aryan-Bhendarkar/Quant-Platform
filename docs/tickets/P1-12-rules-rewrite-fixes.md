# P1-12: Build the rules rewrite (fixes 1 to 15)

- Phase: 1
- Status: in progress
- Depends on: P1-05, P1-08, P1-09
- protected: owner-mode
- Spec: docs/research/rules-rewrite-2026-12-29.md (the fix numbers below are its numbers)

## Goal

Backtest, paper and live follow the rules as rewritten, so the practice stage (build order step 4)
can be built.

## How to work it

One owner-mode session, several small pull requests in this order. Test first. Each gets the
verifier's and the risk reviewer's sign-off; only Aryan merges. The doc was checked by reading
only, so check each fix against the code first and record any disagreement instead of guessing.

## Acceptance criteria

- [x] PR 0, paper capital: protected `capital.paper_capital_inr: 1000000` (config and `Capital`
      model), used as the default by backtest, validate, holdout, the tracking rerun and the paper
      order system and broker starting cash; `--capital` help updated. Tests: a default
      `qp validate` pass unlocks the holdout; the holdout run uses that capital; the live ceiling
      is unchanged. Note: no tracking rerun exists in code yet (P2-06); it will get the same
      default through `backtest`
- [x] PR A, sectors: pass dated sector labels into the backtest (today it passes none, so the gate
      would reject every share buy) and fix 4 (unlabelled shares and the 95% label check). The check reads the months a run can use, before the holdout
- [x] PR B, rules that cannot all be true: fixes 1 to 3 (ETF caps, 5-session build plan, the gate
      inside the backtest), then fixes 5 and 6 (15% volatility target, one `capital_share` and the
      21% drawdown gate). Done as two pull requests: 5, 6 and 1 first, then 2 and 3. Nothing calls
      `Oms.set_plan` yet (the daily run is build order step 3).
- [x] PR C, ladder and halts: fixes 7 to 9, and the practice restart rule in the limits table. Readings
      taken where the text was silent: order-error and unreadable halts freeze like stale data (only
      drawdown and manual halts sell); the second-kill review applies to the gate and live switch,
      not the practice one; the backtest never restarts from a lifetime halt, as nobody signs. The
      practice stage that uses `KillSwitch(practice=True)` is build order step 4.
- [x] PR D, orders and holdings: fixes 10 to 13. Split in two, as PR B was. No exchange-band data
      source exists yet, so a forced sell uses 5% and retries at 2%. The decision engine's hard exits
      are not wired into the OMS; `FORCED_ORIGIN` is what they should use. Fix 11 readings: "the
      book" in the 20% test is total equity at last prices; under stress the ladder judges
      the book at last prices, so a fall it still shows fires, and nothing lifts or restarts; a name
      past 21 sessions is settled at zero and no longer counts towards stress; a demerger is not yet told apart (only merged securities are).
      Whoever wires the daily run must supply `SessionData.merged` and `MarketContext.ex_dates` and
      `bands`, and must treat "not loaded" as unknown. Owner decision 2026-12-31 (ADR 0027): unchecked
      prices alert and are retried; after 5 sessions nothing is bought or sold, with no halt. The
      daily run must supply `MarketContext.unchecked_sessions` (`pipelines.paper`), and a covariance
      in which a stuck name keeps its last volatility (the backtest's `with_stuck`).
- [x] PR E, first start and tracking: fix 14. Fix 15 and the restart rule have no code yet (nothing
      reads `paper_gate`): record both beside those keys in `config/validation.yaml` and add their
      enforcement to P2-06 in `docs/tickets/README.md`. Done as `KillSwitch.first_start(human, journal)`.
      It trusts the caller to name the journal the order system will keep, so build order step 4 must
      take the switch folder and the journal path from the same source as the `Oms`, never from typed
      input. No command calls it yet. A first write that fails uses up the start (it fails safe).
- [ ] PR F, fences: add `src/qp/decision/limits.py` and `stops.py` to the protected list (hook,
      CODEOWNERS, tests); apply `docs/proposals/2026-12-30-advisor-scoring.md`
- [ ] `scripts\windows\check.ps1` passes on every pull request

## Not in this ticket

- Build order step 4: practice mode, its own data folder, orders wired into the daily run.
- The T-bill series and the holdout pass rules that need it (build order step 3).
- The research fence and candidate registry from the self-improving plan: a later ticket.
- Sector coverage (build order step 1): not protected.
