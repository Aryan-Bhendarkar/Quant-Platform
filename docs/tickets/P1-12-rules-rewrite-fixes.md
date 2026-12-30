# P1-12: Build the rules rewrite (fixes 1 to 15)

- Phase: 1
- Status: todo
- Depends on: P1-08, P1-09
- protected: owner-mode
- Spec: docs/research/rules-rewrite-2026-12-29.md (the fix numbers below are its numbers)

## Goal

Backtest, paper and live follow the rules as rewritten, so practice paper can start.

## How to work it

One owner-mode session, several small pull requests in this order. Test first. Each gets the
verifier's and the risk reviewer's sign-off; only Aryan merges. The doc was checked by reading
only, so check each fix against the code first and record any disagreement instead of guessing.

## Acceptance criteria

- [ ] PR A, rules that cannot all be true: fixes 1 to 3 (ETF caps, 5-session build plan, the gate
      inside the backtest)
- [ ] PR B, one rule set everywhere: fixes 4 to 6 (unlabelled shares and the 95% label check, 15%
      volatility target, one `capital_share` and the 21% drawdown gate)
- [ ] PR C, ladder and halts: fixes 7 to 9, and the practice restart rule in the limits table
- [ ] PR D, orders and holdings: fixes 10 to 13
- [ ] PR E, first start and tracking: fixes 14 and 15; a restart with a written reason in the log
      does not count as a manual override
- [ ] PR F, fences: add `src/qp/decision/limits.py` and `stops.py` to the protected list (hook,
      CODEOWNERS, tests); apply `docs/proposals/2026-12-30-advisor-scoring.md`
- [ ] `scripts\windows\check.ps1` passes on every pull request

## Not in this ticket

- The T-bill series and the holdout pass rules that need it (build order step 3).
- The research fence and candidate registry from the self-improving plan: a later ticket.
- Sector coverage (build order step 1): not protected.
