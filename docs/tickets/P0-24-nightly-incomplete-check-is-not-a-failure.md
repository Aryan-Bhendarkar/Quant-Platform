# P0-24: A late run is not a lag problem

- Phase: 0
- Status: review
- Depends on: P0-14, P0-22
- protected: no

## Goal

The nightly run must not fail loudly every morning for a harmless reason.

## Why

NSE's MCP bulk quotes move on at the next session. `nse_check` flagged "bulk quotes already past
the session on a normal night" whenever the session being processed was the latest completed one,
including on the next morning or a weekend run, where a sample is expected. After three such
"incomplete" sessions the run failed (seen 2026-12-20 and 2026-12-21 mornings).

## Acceptance criteria

- [x] A normal night is only a run on the session's own evening (IST date equals the session)
- [x] A run on a later day passes as `ok` or `sampled` and sets no lag problem (test:
      `test_a_run_after_the_session_day_is_not_a_normal_night`, red before the change)
- [x] The evening test `test_sampling_on_a_normal_night_does_not_pass` is unchanged and still passes
- [x] A confirmed close mismatch still fails the step (untouched code path; existing tests)
- [x] `scripts\windows\check.ps1` green (824 passed, 3 skipped)
- [x] Independent verifier sign-off (PASS; asked for the wrong-close test, added)
- [ ] Real-data check: seven nightly runs in a row end `status=0` (unverified, needs a week)

## Seen since (2026-12-27): the normal-night assumption does not hold

Every run on a session's own evening found NSE's bulk quotes already past the previous session:
12-17, 12-18, 12-21, 12-22, 12-24 (5 of 5; reports for 12-16, 17, 18, 21, 23). Later-day runs were
`sampled`. Three `incomplete` sessions in a row fail the run, so evening runs on 12-28 and 12-29
would likely fail the 12-29 run. The real-data box stays unticked. Needs a decision on the check's
rule; nothing was changed.

## Decision and fix (2026-12-27, ADR 0024)

The owner approved: an `incomplete` result with no mismatch marks the run degraded, with an alert,
instead of counting towards the three-session stop. Built only for the case where NSE had moved on
and the whole sample was confirmed.

As built before this, the run did not stay stuck: a failed session was retried on a later day,
passed on a sample and the backlog was processed. So lag nights failed about every third evening.

- [x] Exempt only `lag_only` reports; every other `incomplete` and `skipped` counts, `suspect`
      (also from an earlier night) still fails, `blocked` is unchanged
      (`tests/test_nse_lag.py`, red before the change)
- [x] A `lag_only` night neither counts towards the three nor resets it
- [x] The step is `degraded`; result and alert name the session, the confirmed count of the daily
      symbols in scope and the number of partly verified sessions since the last passing check;
      from the fifth on they ask for a look
- [x] Review fixes: a non-finite close is unverified; a night is exempt only with closes held
      for 90 % of the expected daily symbols (compared with one earlier day) and a whole sample
      confirmed; broker rows are sampled in the session's order
- [x] A suspect session stays suspect until every symbol that differed is confirmed or accepted
- [x] `close_verification` says which closes may be used; P1-09 and P1-10 must use it
- [x] Many lag nights through `run_daily` keep storing prices and risk flags, then a mismatch stops
      the run
- [x] No existing test changed
- [x] `scripts\windows\check.ps1` green (2083 passed, 3 skipped)
- [ ] Real-data check: the first evening reports after the merge show `lag_only: true` (needs NSE's
      bulk quotes to carry a later date; old reports did not record the dates, so unverified)
- [x] Verifier and risk-security review
