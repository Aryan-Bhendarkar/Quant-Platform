# ADR 0021: An NSE website refusal blocks every website caller until the owner clears it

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

Scope: NSE and NSE Indices **website** requests made through `qp.data.nse_web`. The MCP server
(`mcp.nseindia.in`) is **not** covered by this ADR (see the gap below, closed by ADR 0023).

1. Every caller that sends NSE website requests asks `qp.data.nse_web.block_reason()` first (the daily steps,
   `qp data fetch`, `qp data circulars search`) and records a refusal with `remember_refusal()`.
   The shared transport (`nse_transport()`) also checks the record on every NSE request, using
   `QP_DATA_DIR`, and records a refusal itself when it raises one, so a future caller that forgets
   still sends nothing. It checks again after the pacing wait, just before sending.
2. The record is `QP_DATA_DIR/state/nse_refusal.json`: host, HTTP status, time, run id, reason. It is
   written to a uniquely named temp file and renamed (retrying briefly if Windows holds the file).
   `nse_blocked.txt` is still written beside it. A process-wide latch is set before any write, so
   the same run sends nothing more whatever happens on disk. If the record cannot be written, the
   flag is written instead. If neither can be written, the run says so loudly (`NOT recorded`;
   the daily bhavcopy step fails). **In that one case the next run does not know about the
   refusal**: the owner must stop the scheduled task and fix the data folder.
3. **The block does not expire.** No time passing, no later run and no retry clears it. Only the
   owner does, with `qp data nse-clear`, after checking why NSE refused. It also works when the record is unreadable. A newer refusal replaces
   the record but changes nothing about who may clear it.
4. **Fail safe:** a state file that is missing fields or cannot be parsed counts as blocked. A
   legacy `nse_blocked.txt` found alone blocks too.
5. A block is reported as `Blocked: ...` on the CLI, in the run log (warning), in the daily run's
   result and alert (from the news step and the bhavcopy step; the run still succeeds) and, by the
   session, under "Blocked" in `docs/HANDOFF.md`.
6. These also count as a refusal: a status-200 answer that is not JSON or cannot be decoded, a JSON
   object with no rows whose error field says access was denied, an HTML page served for a `.csv`,
   `.txt`, `.dat` or `.json` file, and a redirect off NSE or with no usable target. A redirect to
   another NSE host is not one (`NseMovedError`): NSE moves files between its hosts.

## Consequences

- The scheduler cannot touch a refusing host again until the owner decides to. The cost is that a
  short rate-limit (429) also needs one manual command.
- A timed cool-down (for example one polite request a day after a refusal) is a possible later
  change. It would soften ADR 0017 clause 6 and CLAUDE.md, so it needs the owner's approval first.
- Gap at the time of this decision, since closed: the nightly `nse_check` step talked to
  `mcp.nseindia.in`, which ADR 0017 treats separately. It did not read this record, retried a 401,
  403, 429 or 451, and persisted no stop. Follow-up ticket P0-25 closed it in ADR 0023 (proposed).
- The record lives in a file, not `state.duckdb`, because CLI commands are not its writer.
