# P0-09: Daily run command with catch-up

- Phase: 0
- Status: review
- Depends on: P0-01
- protected: no
- Spec: docs/architecture/system-spec.md §8; ADR 0006

## Goal

One scheduled job does the whole day's work and leaves the laptop alone the rest of the time.

## Acceptance criteria

- [x] `uv run qp run daily`: a step registry; each step declares what it needs and is skipped until built
- [x] Works out pending trading sessions from the NSE holiday calendar and the last successful session; processes them in order
- [x] Idempotent: running twice in a row does nothing the second time and exits in under 5 seconds
- [x] Halts and alerts if more than `max_pending_sessions_to_catch_up` sessions are pending
- [x] Writes a run record (start, end, steps, status) to `state.duckdb`; Telegram summary if configured
- [x] `qp run daily` holds a lock file; `scripts\windows\run_daily.ps1` wraps it with below-normal priority, 4 threads, 30-minute timeout and the healthchecks.io ping
- [x] Deferrable: honours Eco mode and its deadline from `config/modes.yaml` once the mode agent exists
- [x] Peak memory measured and below 2 GB

## Real-data check

- [x] Triggered from Windows Task Scheduler three times in one day: first run works, the next two exit at once.

## Results (2026-12-08)

- Task Scheduler, three runs: result 0 each; 7.2 s, 4.0 s, 4.0 s including task start. The first
  processed session 2026-12-08, the next two reported nothing pending.
- Peak memory 68 to 71 MB, `qp` alone in 0.53 s, with only the health check step built (measured
  with a placeholder calendar).

## Not yet exercised

- A real Telegram message (not configured yet); sending is tested with a stub.
- The healthchecks.io ping and the 30-minute timeout.
