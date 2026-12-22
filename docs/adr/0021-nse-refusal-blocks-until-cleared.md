# ADR 0021: An NSE refusal blocks every caller until the owner clears it

- Status: proposed (the owner reviews it with the P0-19 branch)
- Date: 2026-12-22
- Amends: ADR 0017 (clause 6 gets a mechanism; its "A block must not be retried by the scheduler"
  consequence is kept as written)

## Context

ADR 0017 makes a 401, 403, 429, 451 or captcha a stop, and CLAUDE.md says a refusal is never retried.
Task Scheduler starts a new process each day, so a stop held in memory is forgotten. Before P0-19
only the news and bhavcopy steps read the `nse_blocked.txt` flag; `qp data fetch` and the circular
search did not.

## Decision

1. Every caller that sends NSE requests asks `qp.data.nse_web.block_reason()` first (the daily steps,
   `qp data fetch`, `qp data circulars search`) and records a refusal with `record_block()`. The
   shared transport (`nse_transport()`) also checks the record on every NSE request, using
   `QP_DATA_DIR`, so a future caller that forgets still sends nothing.
2. The record is `QP_DATA_DIR/state/nse_refusal.json`: host, HTTP status, time, run id, reason. It is
   written to a uniquely named temp file and renamed (retrying briefly if Windows holds the file).
   `nse_blocked.txt` is still written beside it. If writing the record fails, the step still
   reports the refusal as blocked.
3. **The block does not expire.** No time passing, no later run and no retry clears it. Only the
   owner does, with `qp data nse-clear`, after checking why NSE refused. A newer refusal replaces
   the record but changes nothing about who may clear it.
4. **Fail safe:** a state file that is missing fields or cannot be parsed counts as blocked. A
   legacy `nse_blocked.txt` found alone blocks too.
5. A block is reported as `Blocked: ...` on the CLI, in the run log (warning) and, by the session,
   under "Blocked" in `docs/HANDOFF.md`.

## Consequences

- The scheduler cannot touch a refusing host again until the owner decides to. The cost is that a
  short rate-limit (429) also needs one manual command.
- A timed cool-down (for example one polite request a day after a refusal) is a possible later
  change. It would soften ADR 0017 clause 6 and CLAUDE.md, so it needs the owner's approval first.
- Known gap: the nightly `nse_check` step talks to `mcp.nseindia.in`, which ADR 0017 treats
  separately; it does not read this record.
- The record lives in a file, not `state.duckdb`, because CLI commands are not its writer.
