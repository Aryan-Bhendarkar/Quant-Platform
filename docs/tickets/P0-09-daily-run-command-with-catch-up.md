# P0-09: Daily run command with catch-up

- Phase: 0
- Status: todo
- Depends on: P0-01
- protected: no
- Spec: docs/architecture/system-spec.md §8; ADR 0006

## Goal

One scheduled job does the whole day's work and leaves the laptop alone the rest of the time.

## Acceptance criteria

- [ ] `uv run qp run daily`: a step registry; each step declares what it needs and is skipped until built
- [ ] Works out pending trading sessions from the NSE holiday calendar and the last successful session; processes them in order
- [ ] Idempotent: running twice in a row does nothing the second time and exits in under 5 seconds
- [ ] Halts and alerts if more than `max_pending_sessions_to_catch_up` sessions are pending
- [ ] Writes a run record (start, end, steps, status) to `state.duckdb`; Telegram summary if configured
- [ ] `qp run daily` holds a lock file; `scripts\windows\run_daily.ps1` wraps it with below-normal priority, 4 threads, 30-minute timeout and the healthchecks.io ping
- [ ] Deferrable: honours Eco mode and its deadline from `config/modes.yaml` once the mode agent exists
- [ ] Peak memory measured and below 2 GB

## Real-data check

- [ ] Triggered from Windows Task Scheduler three times in one day: first run works, the next two exit at once.
