# Owner mode and the protected-zone guard

Nothing in this file changes the guard or its setting. It explains them, and says what the lead
recommends. Aryan decides.

## How the guard works (verified by reading `.claude/hooks/protect_paths.py` and `.claude/settings.json`)

1. `.claude/settings.json` registers a **PreToolUse hook** that runs before every Edit, Write,
   Read, Bash and PowerShell call.
2. The hook blocks (exit code 2) any edit of: `src/qp/risk/`, `src/qp/validation/`, `config/`,
   `.claude/hooks/`, `docs/research/trial_ledger.csv`, `.claude/settings.json`, and any `.env` file.
   It also blocks shell commands that look like a write to those paths, and any read of `.env`.
3. **The only switch is the environment variable `QP_OWNER_MODE=1`.** If the hook sees it, it
   allows everything and does not look at paths at all.
4. The hook reads the variable from Claude Code's own process environment, not from the Bash tool.
   So an agent cannot turn it on from inside a session. Only the person who starts Claude Code can
   (`$env:QP_OWNER_MODE=1; claude` in PowerShell).
5. A second layer is meant to exist on GitHub: `.github/CODEOWNERS` lists the same paths with
   `@Aryan-Bhendarkar`. **That layer is currently not active**: `main` has no branch protection
   (GitHub API answered 404 "Branch not protected"), so a code-owner review is not required to merge.

### What the guard does not cover (honest limits)

- In owner mode the hook allows everything, including editing the hook itself and the trial ledger.
- The shell check is a text pattern. A cleverly written command could slip past it. The hook's own
  header calls it "a guard rail, not a vault".
- Branch protection is the real second lock, and it is off.

## What "owner mode" costs us today

Protected tickets cannot be built without it: P0-20, P0-23 (code half), P1-03 validation harness,
P1-04 trial ledger and deflated Sharpe, P1-05 holdout, P1-08 risk engine. That is the entire money
path. Without owner mode the autonomous run can build data, features, strategies and portfolio
construction, then must stop and write proposals.

## The options

| Option | What it is | Pros | Cons |
| --- | --- | --- | --- |
| **A. Keep the guard on, always** | Agents write proposals for protected code; Aryan applies them in owner mode when awake | Safest; nothing changes | Slow. Overnight runs stall at P1-03. Every protected change waits for Aryan |
| **B. Owner mode only in a fenced build session (recommended)** | Aryan starts one session with `QP_OWNER_MODE=1` on a dedicated branch or worktree for protected tickets only. First he turns on branch protection (PR + code-owner review required, no force-push). Every protected diff must carry the independent verifier's and the risk reviewer's sign-off in the PR before he clicks merge | Fast overnight. Nothing reaches `main` without his click, so a wrong edit to costs, tax or risk is caught by a second pair of eyes and by git history. Leaves the guard file untouched | He must start the session himself. He must still read the sign-offs before merging. Owner mode removes path protection inside that session, so the agent could in theory edit the hook or the ledger; the fence is the PR review, CODEOWNERS and tests that fail if the ledger loses rows |
| **C. Remove the guard for the build** | Delete or neuter the hook, or set `QP_OWNER_MODE=1` in his permanent shell | Fastest, no restarts | Every session, including the weekly research agent that must never touch the holdout or the ledger, can edit money logic. One bad edit could quietly make results look better. Hard to notice and hard to undo; not recommended |

## Pick

**Option B**, with two prerequisites that only Aryan can do: (1) switch on branch protection for
`main` (Settings, Branches, require a pull request and a code-owner review); (2) start the session
with `$env:QP_OWNER_MODE=1; claude`. The team's rule (docs/TEAM.md) already says no change to
costs, tax, risk or orders merges without the verifier's and the risk reviewer's written sign-off,
so he reads two short verdicts instead of every line.

Until he says yes, the guard and the setting stay exactly as they are, and the lead works only the
tickets that are not protected.


## Decision and what was applied (2026-12-21)

Aryan chose **option B**. Applied:
- Branch protection on `main`: a pull request, one code-owner review and the passing `check` are required; no force-push, no deletion. Admin bypass is left on, because GitHub will not let one person approve their own PR. In practice **every merge is now Aryan's click** (the GitHub merge button offers the bypass). Agents do not use the bypass.
- `scripts\windows\owner_session.ps1 -Ticket P1-03 -Slug validation-harness` starts the fenced session: a new git worktree and branch, `QP_OWNER_MODE=1` set only while `claude` runs: a try/finally clears it and returns you to your folder when claude exits (an earlier version left it set in the window; fixed after the 2026-12-22 review). The script refuses odd `-Ticket`/`-Slug` values and any folder that is not a `ticket/*` worktree. The guard file and the setting itself are unchanged.
- Each protected diff needs `VERDICT: SIGN-OFF` from the verifier and `SAFE` from the risk-security reviewer in the PR description (docs/TEAM.md).

Honest limits: inside the owner-mode session the hook allows everything, so the fence is the PR, CODEOWNERS and the two sign-offs, not the hook. Because admin bypass exists, a token with admin rights could still merge **or push straight to `main`** (`.claude/settings.json` only denies force-pushes); the rule that agents never do is a rule, not a lock. To turn that into a lock, add a second GitHub account as reviewer and set `enforce_admins` on.

Note: with one GitHub account and one required review, every PR needs the admin bypass to merge, not just protected ones. That is the price of a one-person repo; a second account as reviewer would remove it.

## Change (2026-12-27): merging after review

Aryan asked for merges to happen after review without their click. This replaces "every merge is now
Aryan's click", the "one code-owner review" setting and the "every PR needs the admin bypass" note above.

- **Settings on `main`:** a pull request and the passing `check` are required; no force-push, no
  deletion; admin bypass left on. Required approvals: **0**. Code-owner review is still required for
  files listed in `.github/CODEOWNERS`.
- **Ordinary PRs:** the lead merges once the PR has an Opus review sign-off (both verdicts for money
  logic, docs/TEAM.md) and CI is green, then pulls `main` and runs the commands the PR needs.
- **Protected files** (risk, validation, config, `.claude`, `.github`, trial ledger): built in owner
  mode and merged only by Aryan, with their admin bypass (they cannot approve a PR from their own account).
  Not yet tested that GitHub blocks such a PR, so the lead treats this as a rule.
- **Docs-only PRs** skip the review (docs/TEAM.md step 5); a change to these rules is still reviewed.
- `.claude/skills/finish-ticket` is out of date where it says to wait for the owner before merging.
- Never `--admin` or `--auto`.

The review sign-off is a rule, not something GitHub checks.
