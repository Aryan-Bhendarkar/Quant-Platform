# P0-19: Keep an NSE refusal across scheduled runs

- Phase: 0
- Status: review (check passes; owner to review ADR 0021, proposed)
- Depends on: P0-17
- protected: no
- Spec: ADR 0017 clause 6

## Goal

After an NSE website answers 401, 403, 429 or 451, no scheduled run sends the NSE websites another
request until the owner clears it. The MCP server (`mcp.nseindia.in`) is not covered (P0-25). Moved from P0-16, where it was left unticked.

## Why this exists

P0-17 stores a refusal as a file, `nse_blocked.txt`, and only `pipelines/news.py` reads it. Other
NSE callers do not: `qp data fetch`, the circular search and download in
`src/qp/data/nse_circulars.py`, and any later NSE step. Task Scheduler re-fires `qp run daily`, so
a refusal that one step remembers and another does not becomes an automated retry loop, which
ADR 0017 clause 6 forbids.

## Acceptance criteria

- [x] One place records a refusal and answers "is NSE blocked?", used by every caller that sends a
      request through `qp.data.nse_web`. Decide whether it is the flag file or `state.duckdb`
      (the daily run is its only writer, so a CLI command would need the file).
- [x] A refusal in one step stops the others in the same run and in the next scheduled run.
- [x] The owner clears it with one documented command; nothing clears it automatically.
- [x] Tests: a refusal in `qp data fetch` blocks the news step, and the reverse; a cleared block
      allows the next request.
- [x] `scripts\windows\check.ps1` passes.

## Notes

- The block never expires; only `qp data nse-clear` ends it (ADR 0021). A timed cool-down would
  need the owner's approval.
- The shared transport also refuses to send while the record exists (uses `QP_DATA_DIR`).
- Known gap, not in scope: the nightly `nse_check` step uses `mcp.nseindia.in`, which ADR 0017
  treats separately; it does not read the refusal record and retries refusals (ticket P0-25).
- Review fixes: the transport records refusals itself; a process-wide latch; a flag-file fallback
  and a loud `NOT recorded` failure; a re-check after the pacing wait; `nse-clear` works on an
  unreadable record.
- Second review (PR #36): a block page that is not UTF-8, a JSON denial, HTML served for a text
  file and a redirect with no usable target are recorded too; a blocked bhavcopy step is named in
  the run's result and alert.
