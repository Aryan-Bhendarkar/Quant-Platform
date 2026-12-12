---
description: Resume the build autonomously from docs/HANDOFF.md, one ticket at a time, until blocked or out of budget
argument-hint: "[max tickets this session, default 2]"
---

You are resuming the quant platform build while the owner is away.

1. Read `docs/HANDOFF.md`, then `CLAUDE.md`, then `docs/tickets/README.md`.
2. Check `git status` and the current branch. If there is uncommitted work, finish or commit it
   first (using the machine's configured git identity; if none is set, stop and record it under
   "Blocked").
3. Take the next ticket from "Next tickets, in order" in the handoff whose dependencies are done
   and which does not need the owner. Skip `protected: owner-mode` tickets unless
   `$env:QP_OWNER_MODE` is `1`.
4. Work it exactly as `/next-ticket` describes: own branch, test first where required,
   `scripts\windows\check.ps1` green, quant-reviewer for data/signal changes, tick criteria, set the
   ticket to `review`, commit. Do not push or merge.
5. When a step needs the owner (manual downloads, emails, secrets, decisions, protected code),
   do everything up to that point, write the exact request under "Blocked" in the handoff (what,
   where, why), and move to the next independent ticket.
6. Repeat until you have finished `$ARGUMENTS` tickets (default 2), every remaining ticket is
   blocked, or the context is getting full.
7. Before stopping, update `docs/HANDOFF.md`: "Status", "Next tickets, in order", "Blocked", and a
   dated "Last session" entry (tickets done, tests run with results, anything surprising). Commit it.

NSE and NSE Indices websites: automated downloads are allowed, but only through
`qp.data.nse_web.nse_transport()` and only inside ADR 0017's budget — at most 4 requests a
minute, one at a time, 60 per run, cached, one honest User-Agent, and a 403 or 429 is a stop you
report rather than retry. Bulk backfills are still owner downloads. Never run third-party dataset
code. Never weaken a gate to make something pass.
