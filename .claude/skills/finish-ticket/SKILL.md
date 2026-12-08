---
name: finish-ticket
description: Use when a build ticket's work is complete and needs checking, a pull request, or merging.
---

# Finish a ticket

1. Run `.\scripts\windows\check.ps1`, and the ticket's real-data check if it has one.
2. Run the `quant-reviewer` or `risk-auditor` agent where `CLAUDE.md` requires it.
3. Tick only criteria with evidence. List what was not exercised. Set status `review` in the ticket
   and the index.
4. Commit in small logical steps with conventional messages (`feat`, `fix`, `docs`, `build`) and the
   configured git identity. No assistant attribution lines.
5. Push, open a pull request with: what changed, how it was tested (real output), what is left open.
   Short and plain; the repository is public and read by recruiters.
6. Wait for CI. Do not merge until the owner says so.
7. On "merge": set status `done` on the branch, wait for CI, merge with a merge commit (not squash),
   then update local `main`.

The scheduled task runs whatever branch is checked out. Do not leave the folder on a branch whose
daily run would fail.
