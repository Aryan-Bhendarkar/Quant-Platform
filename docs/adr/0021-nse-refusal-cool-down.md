# ADR 0021: An NSE refusal is remembered for 24 hours

- Status: accepted (proposed by the data engineer; the owner reviews it with the P0-19 branch)
- Date: 2026-12-22
- Amends: ADR 0017 (clause 6 and its "A block must not be retried by the scheduler" consequence)

## Context

ADR 0017 makes a 401, 403, 429, 451 or captcha a stop. Task Scheduler starts a new process each
day, so a stop held in memory is forgotten. Before P0-19 only the news and bhavcopy steps read the
`nse_blocked.txt` flag; `qp data fetch` and the circular search did not.

## Decision

1. Every caller that sends NSE requests asks `qp.data.nse_web.block_reason()` first (the daily steps,
   `qp data fetch`, `qp data circulars search`) and records a refusal with `record_block()`.
2. The record is `QP_DATA_DIR/state/nse_refusal.json`: host, HTTP status, time, run id, reason.
   It is written to a temp file and renamed. `nse_blocked.txt` is still written beside it.
3. **Cool-down: 24 hours** (`REFUSAL_COOL_DOWN`). No request is sent until it has passed. After it,
   the next run may try once; another refusal starts a new 24 hours. This is not a retry loop: it is
   one polite request a day, after the host said no a day earlier. The owner can instead keep the
   block by not running anything, or lengthen the constant with a new ADR.
4. **Fail safe:** a state file that is missing fields or cannot be parsed counts as blocked. A
   legacy `nse_blocked.txt` found alone blocks and never expires by itself.
5. **Owner command:** `qp data nse-clear` deletes both files at once. Nothing else clears a block
   before the cool-down ends.
6. A block is reported as `Blocked: ...` on the CLI, in the run log (warning) and, by the session,
   under "Blocked" in `docs/HANDOFF.md`.

## Consequences

- The scheduler cannot hammer a refusing host; the worst case is one request per day.
- 24 h is a judgement, not an NSE-published figure. If NSE answers a probe with another 429, the
  clock restarts; if refusals persist for days, treat NSE as closed to us and fall back to owner
  downloads.
- The record lives in a file, not `state.duckdb`, because CLI commands are not its writer.
