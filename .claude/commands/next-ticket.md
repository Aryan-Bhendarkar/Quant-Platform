---
description: Pick up the next open build ticket and implement it end to end
argument-hint: "[ticket id, e.g. P0-03] (optional)"
---

1. Read `CLAUDE.md` and `docs/tickets/README.md`.
2. Ticket: if `$ARGUMENTS` names one, use it. Otherwise take the first ticket in the index whose
   status is `todo` and whose dependencies are all `done`.
3. Read the ticket and the spec sections it links. Restate in 3–5 lines what you will build and
   how you will prove it works. If anything is ambiguous, ask before coding.
4. `git switch -c ticket/<id>-<slug>` from an up-to-date `main`.
5. Test first for money, risk, validation, execution and data-quality code. Then implement.
6. Run `.\scripts\windows\check.ps1` (`make check` on Linux). Run the ticket's real-data check if it has one.
7. If the ticket touches features, labels, strategies, backtests or decisions, ask the
   `quant-reviewer` agent to review and fix what it finds.
8. Tick the acceptance criteria in the ticket file, set its status to `review`, update the index.
9. Commit with the machine's configured git identity and open a PR with: what changed, how it was
   tested (paste outputs), and anything left open.
