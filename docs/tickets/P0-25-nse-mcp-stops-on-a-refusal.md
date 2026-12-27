# P0-25: The NSE MCP client stops on a refusal

- Phase: 0
- Status: review
- Depends on: P0-14, P0-19
- protected: no
- Spec: ADR 0017 clause 6, ADR 0021 (known gap)

## Goal

A 401, 403, 429 or 451 from `mcp.nseindia.in` is a stop, not something to retry.

## Why

`NseMcp._request` in `src/qp/data/nse_mcp.py` treats every `HTTPError` alike: it retries after 2 s
and 5 s, including 401, 403, 429 and 451. `nse_check` then records `skipped`, and the next
scheduled run asks again, because no stop is persisted.

## Acceptance criteria

- [x] A 401, 403, 429 or 451 is not retried (test first: exactly one request is sent)
- [x] No further MCP request is sent in the same run, and the stop is persisted across runs until
      the owner clears it with a documented command
- [x] Decide, and record in an ADR, whether it shares the website record or has its own
- [x] Other failures (500, timeouts) still retry as today
- [x] `scripts\windows\check.ps1` passes
