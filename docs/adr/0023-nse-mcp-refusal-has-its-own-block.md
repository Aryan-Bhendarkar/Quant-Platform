# ADR 0023: A refusal from the NSE MCP server blocks MCP requests, in its own record

- Status: proposed (the owner reviews it with the P0-25 branch)
- Date: 2026-12-27
- Follows: ADR 0021 (same rules, for `mcp.nseindia.in`); closes its known gap

## Context

The MCP client retried a 401, 403, 429 or 451 twice and kept no record, so the next scheduled run
asked again. ADR 0021 stops this for the NSE websites only. ADR 0017 treats the MCP server as a
separate service: its own limit (at most 1 call a second, with caching), published for programs to
call, on its own host. The nightly use of it is a cross-check; the official bhavcopy from the
websites is the price of record (ADR 0020).

## Decision

1. These are a stop: one request, no retry, nothing more in that run.
   - HTTP 401, 403, 429 or 451.
   - Any 3xx. Redirects are not followed.
   - Status 200 with a body or tool text that is markup (starts with `<`).
   - Status 200 with one of these worded as a denial: an `error` value or an entry of an `errors`
     list (JSON-RPC or in a tool's answer; an error's `type` counts), the text of a failed tool call, or text that is not JSON. A `message`, `title` or
     similar field counts only in an object with no rows or nested data.
   - A `code`, `status`, `statusCode` or `httpStatus` (also `status_code`, `http_status`) of 401,
     403, 429 or 451 (number or string) in or beside an `error`, or in its `data`; or in a failed
     answer with no `error`. An `error` that is itself one of the numbers also counts.
   - Any other error status whose body, in its first 64 KiB, is worded as a denial or captcha.
     Markup alone does not count there, so a plain 502 or 503 gateway page is retried.

   "Worded as a denial" means `nse_web.DENIAL_TEXT` (access or request denied or blocked,
   forbidden, unauthorised, too many requests, rate limit, captcha), "rate-limited", "throttled",
   "quota exceeded", "you have been blocked" (also "your IP, access, request or client"), or
   "HTTP" (with or without a version or "Error"), "status" or "error code" followed by one of the
   four numbers. A bare "code 451" is not.

   Other failures are handled as before: 500, timeouts, cut-off JSON and an empty 200 body are
   retried, and "no data" for a symbol is an ordinary error. An empty body is a refusal on the
   websites (ADR 0017) but not here.
2. **The MCP server has its own record**, not the website one:
   `QP_DATA_DIR/state/nse_mcp_refusal.json`, with the flag `nse_mcp_blocked.txt` beside it. A
   website refusal does not stop MCP, and an MCP refusal does not stop the websites.
3. It does not expire. Only the owner clears it, after checking why NSE refused:
   **`qp data nse-mcp-clear`**. `qp data nse-clear` does not clear it.
4. Fail safe, as ADR 0021: an unreadable record blocks, a flag found alone blocks, an in-process
   latch is set before any write, and if neither file can be written the run fails with
   `NOT recorded`.
5. A blocked check has the status `blocked`, never a pass. A mismatch confirmed before the refusal
   still gives `suspect`. The daily step is recorded as `degraded`, and the note
   `blocked, qp data nse-mcp-clear to retry (...)` is in the run log, the result and the alert.
6. `qp data verify` prints `Blocked:` and exits 1 while blocked (`--no-mcp` still works). If the
   refusal comes part-way, it writes no report and no verified flags.

## Consequences

- A blocked check does not fail the daily run, however long it lasts, as with the website block.
  Prices and risk flags carry on; the step is `degraded` and every result and alert carries the
  note. So the closes go unchecked against NSE MCP until the owner acts on the note.
- The 3-sessions rule is unchanged for `skipped` and `incomplete`, and `suspect` still fails the
  run. Blocked sessions are not passes, so a `skipped` night just after clearing can count them.
- The wording test can stop on an error that was not meant as a refusal. The cost is one manual
  command.
- After a refusal on one host we still call the other. Both are NSE's, so if the owner would rather
  stop everything on any NSE refusal, that is a change to clause 2.
- `.mcp.json` lists MCP servers on the same host, which this record does not govern, so Claude
  sessions must not use them while a block is recorded.

## Alternatives considered

- **Share the website record.** Simpler for the owner (one command), but a 429 from the cross-check
  would stop the official bhavcopy, filings and reference files, and a website refusal would stop
  the cross-check of the broker prices that then serve the day.
- **One record, checked by both, cleared by one command.** Same cost as sharing.
