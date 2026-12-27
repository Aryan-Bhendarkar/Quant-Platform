# TEAM: who does what, and how a ticket flows

The platform is built by a small virtual quant firm. The **lead (orchestrator)** plans, writes
briefs, integrates, commits and reports to Aryan. Workers are Claude Code subagents defined in
`.claude/agents/`. The model is chosen by how hard the job is: the expensive model where being
wrong costs money, the mid model for building, the cheap model for chores.

| Role (agent file) | Model | Does | Must not |
| --- | --- | --- | --- |
| Lead / orchestrator (main session) | session model | Plans, briefs, integrates, commits, opens PRs, decides, reports | Skip a gate to save time |
| `quant-researcher` | opus | Hypotheses, experiment design, reading tear sheets, ADRs, plain-word explanations | Write production code; tune after a failure |
| `verifier` (independent) | opus | Hunts look-ahead, leakage, survivorship, overfitting, cost realism; re-runs claimed numbers | Review its own work; edit tests |
| `risk-security-reviewer` | opus | Order paths, limits, kill switch, tax and cost arithmetic, secrets, network use | Approve a path it could not trace |
| `strategy-developer` | sonnet | Strategies, features, portfolio construction, ensemble code, with tests | Touch the protected zone |
| `data-engineer` | sonnet | Ingestion, pipeline, store, CLI, paper-engine plumbing, alerts | Bypass `nse_transport()`; add paid services |
| `test-engineer` | sonnet | Unit, property, leakage, golden and failure-injection tests; audits others' tests | Loosen or skip a test |
| `routine-checker` | haiku | Runs checks, reads nightly logs, lists PRs, counts tickets | Change anything |

Older agents `quant-reviewer`, `risk-auditor`, `research-agent` stay for the existing commands
(`/next-ticket`, `/weekly-research`); `verifier` and `risk-security-reviewer` are their stricter
successors for new work.

## How a ticket flows

1. **Plan.** Lead reads the ticket and `HANDOFF.md`, checks dependencies and whether it is protected.
   Researcher writes the hypothesis or spec when the ticket is research. Lead writes a self-contained
   brief per worker: goal, files in and out of scope, decisions already made, tests to run, report
   format, stop clause. Anything needing Aryan is queued, not guessed.
2. **Build.** Branch `ticket/<id>-<slug>` from `main`. Test engineer writes the failing tests first
   for money code; strategy developer or data engineer makes them pass. Workers do not commit.
3. **Test.** Lead re-runs `scripts\windows\check.ps1` itself. A worker's "green" is a claim, not evidence.
4. **Verify.** `verifier` reviews every change touching features, labels, strategies, backtests,
   costs, tax, decisions or data handling, and re-runs any performance number.
5. **Review.** `risk-security-reviewer` reviews every change touching orders, risk, tax, costs,
   secrets or network calls. Routine docs-only changes skip steps 4 and 5.
6. **Merge.** Lead opens the PR with the command output, the verdicts and the "unverified" list.
   CI must be green and any review that steps 4 and 5 require signed off. The lead then merges, pulls `main` and runs what the
   PR needs. PRs touching protected files still wait for Aryan (docs/OWNER-MODE.md, 2026-12-27).
7. **Record.** Lead ticks the criteria, sets ticket status, updates `HANDOFF.md` and `STATUS.md`.

## The money-logic rule

**No change to money logic merges without both the verifier's and the risk-security reviewer's
written sign-off in the PR description.** Money logic means: cost and tax (`qp.validation.costs`,
`config/costs.yaml`), risk limits and the kill switch (`qp.risk`), order creation and routing
(`qp.execution`, any broker adapter), position sizing, and the validation gates. "Sign-off" means a
`VERDICT: SIGN-OFF` or `VERDICT: SAFE` block from a fresh review of the final diff; any later edit
to the diff voids it. A BLOCK verdict stops the ticket until fixed. Protected-zone changes
additionally need owner mode and Aryan's review (docs/OWNER-MODE.md).

## Other standing rules

- Never weaken a test, gate or check to get green. If one looks wrong, write down why and ask.
- Anything not run or not checked is marked **unverified** in the PR and in `STATUS.md`.
- v1 hard limits: no real money, no broker account, no live order API, no paid service.
- Decide small things as a team and record them (ADR for architecture; the PR for the rest). Ask
  Aryan only for decisions that are really his: money, tax interpretation, anything outward-facing,
  protected-zone access, spending. Questions to him are written in plain words with pros, cons and a pick.
- Git identity is the one already configured (`Aryan Bhendarkar`, `gh` user `Aryan-Bhendarkar`).
- Brief hygiene: briefs mark each fact "verified" or "my belief, check it", never assert an unchecked
  negative, and tell workers to stop rather than work around an impossible constraint.
