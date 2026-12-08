---
description: Turn a strategy idea into a hypothesis file and a tested plug-in, then validate it
argument-hint: "<one-line idea>"
---

Idea: $ARGUMENTS

1. Write `docs/research/hypotheses/<today>-<slug>.md` from `docs/research/hypotheses/TEMPLATE.md`.
   Fill in the economic reason, who is on the other side, the expected sign, and the kill
   criterion. If you cannot give an economic reason, stop and say so.
2. Implement `src/qp/strategies/candidates/<slug>.py` on the `Strategy` interface in
   `src/qp/strategies/base.py`. Keep parameters to 3 or fewer. Add unit tests.
3. Ask the `quant-reviewer` agent to review it for look-ahead and leakage before any run.
4. Run `uv run qp validate <slug>` once. Do not rerun with new parameters in this command.
5. Report the tear-sheet gate results in a short table and record the verdict in the hypothesis
   file.
