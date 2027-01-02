# ADR 0027: Unchecked closing prices alert and retry; after 5 sessions, trading stops

- Status: accepted (owner decision, 2026-12-31)
- Date: 2026-12-31
- Changes: rules rewrite fix 11; the three-sessions rule of P0-14 and ADR 0024 (rule 4).

## Context

Fix 11 marks a traded but unchecked close at the last checked one, with no limit on how long. In
review, holdings down 23% with every close unchecked for 10 sessions left equity unchanged, the
drawdown ladder silent and buys going on. Separately, three NSE checks in a row without a pass
failed the daily run, so sessions piled up and the stale-data halt could follow.

## Decision (the owner's)

When closing prices are unchecked: alert, and fetch again automatically on a schedule, with no
halt. If they are still unchecked after 5 trading days: stop new buys, sell nothing, and resume
when they are checked.

## How it is built

- `qp.risk.marks.UNCHECKED_LIMIT = 5`. The gate refuses every buy and sell once
  `unchecked_sessions` reaches it, or is unknown. It is not a kill-switch halt: nothing needs a
  restart, and the next evening with checked prices trades again.
- `pipelines.paper.unchecked_sessions` counts back from the last session while a held close that
  traded is unchecked, or a held name has no close on a session with no official file yet. It is
  judged as known now, so a late file ends the count.
- Every `qp run daily`, including one with nothing pending, asks again for the official file of
  each of the last 6 sessions that lacks it, and alerts while one is missing. The schedule is the
  existing task: weekdays 07:30 and 19:30, and at logon. ADR 0017 limits and ADR 0021 hold: after
  a refusal nothing is asked until the owner runs `qp data nse-clear`.
- The NSE check not passing 3 sessions in a row now alerts instead of failing the run. A
  confirmed mismatch still fails it: that close was checked and is wrong.

## Limits

- The alert needs Telegram; without it the only record is the log and `state.duckdb`.
- A run deferred by Eco mode does not retry.
- Only the last 6 sessions are asked for again. A day already stored from a third party counts as
  held, so it is not asked for.
- Missing files add about 15 s each to a run (ADR 0017 pacing).
- Nothing supplies the count to the paper order system yet (build order step 4).

## Readings the decision did not cover

- A drawdown or manual halt still sells (fix 9), at the last checked close if need be. The
  disaster stops stay at the broker.
- "Sell nothing" includes the -15% sell-down and other forced exits.
- A build plan keeps counting down, so it can lapse while trading is stopped.
- A held name with no bar at all is fix 11's case (35% cut), not an unchecked price.
- The stale-data halt (more than 5 sessions the daily run has not processed) is unchanged. So is
  a session with no prices from any source: it stays pending and counts towards that halt.
