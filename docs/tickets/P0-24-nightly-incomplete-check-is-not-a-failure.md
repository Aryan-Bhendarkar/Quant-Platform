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
