# ADR 0005: A protected zone that agents cannot edit

- Status: accepted
- Date: 2026-12-08

## Context
Claude Code builds the system and a research agent runs weekly. An agent that can edit the risk
engine, validation gates or the trial ledger could, by mistake or by optimising for a passing
result, remove the controls that protect money.

## Decision
`src/qp/risk/`, `src/qp/validation/`, `config/`, `docs/research/trial_ledger.csv` and `.claude/`
hooks and settings are protected. A PreToolUse hook blocks agent edits; GitHub branch protection
and CODEOWNERS require the owner's review. Agents write proposals in `docs/proposals/` instead.
The owner edits protected files by starting Claude Code with `QP_OWNER_MODE=1`, or by hand.

## Consequences
The owner must build or review the protected modules carefully, since agents only propose there.

## Alternatives considered
- Trusting CLAUDE.md alone: instructions can be missed; a hook enforces them.
