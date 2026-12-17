# P0-21: Capital-gains tax history before 2008 and 2018

- Phase: 0
- Status: done (2026-12-17)
- Depends on: P0-16
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §15; ADR 0015; CLAUDE.md rule 3

## Goal

`tax()` works out tax for a trade sold on any date the price history covers (from 2005-01-03), so
a backtest never stops with an error and never uses a rate that was not in force.

## Why this exists

P0-16 listed this as "still open" and, a few lines later, as "out of scope: the current blocks
already cover every FY the owner can have traded". Both cannot be true. The second is true for the
owner's real trades (the account was opened in 2019), but backtests run from 2005, and rule 3 says
every backtest reports after-tax returns. `tax()` picks its rate by sell date, and
`config/costs.yaml` has no rate before 2008-04-01 (short-term) or 2018-04-01 (long-term), so
`_pick()` raises "no stcg rate in force" for any earlier sale. Today that is a hard stop, not a
wrong number, which is the safe failure. It would block the 2008-09 gate window (P1-03).

## What has to be settled (sources first, never from memory)

- Short-term gains on listed shares with STT paid, 2004-10-01 to 2008-03-31: the rate in force
  (expected 10%, to be read from the Finance Act 2004 and 2007 text).
- Long-term gains on the same shares to 2018-03-31: expected exempt (Section 10(38)), so a 0% block.
- The 2018 "grandfathering" of gains up to 2018-01-31 for sales after 2018-04-01. **Owner
  decision, 2026-12-17: model it exactly.** Shares bought before 2018-02-01 and sold from
  2018-04-01 cost the higher of the actual cost and the 2018-01-31 close, capped at the sale
  price. Recorded in ADR 0015, item 9.
- Whether any surcharge or cess belongs here (today it is left out and says so).

## Acceptance criteria

- [x] Each new rate has a cited source (statute or circular) saved under `docs/research/`, with
      its SHA-256, the way P0-16 did it. A rate with no source is marked `assumed` under ADR 0019.
- [x] `config/costs.yaml` gets the earlier STCG and LTCG blocks (an exempt period is a 0% block).
- [x] A test per boundary: the rate the day before and the day of each `effective_from`.
- [x] A test that a sale on 2005-01-03 and one on 2008-03-31 price without error.
- [x] The grandfathering decision is written in ADR 0015 (item 9 and Consequences).
- [x] The P0-16 ticket's "still open" and "out of scope" lines point here.
- [x] `scripts\windows\check.ps1` passes.
- [x] Grandfathering: cost is `max(actual, min(close, sale))`, long-term sales only, a missing close
      raises, tests on both sides of 2018-02-01 and 2018-04-01 and of the 12-month mark.

Owner mode only (`$env:QP_OWNER_MODE=1; claude`): it edits `config/` and the validation package.
