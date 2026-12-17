# P0-18: Prove the circular index windows were complete

- Phase: 0
- Status: todo
- Depends on: P0-16
- protected: no (a gap that changes a rate is a `config/costs.yaml` edit: owner mode)
- Spec: ADR 0017; ADR 0019; `docs/research/p0-16-circular-candidates-2026-12-13.md`

## Goal

Every cost-table block cites a circular found by a search that is known not to have missed one.
Moved from P0-16, where it was left unticked.

## Why this exists

The circular index endpoint caps a response (178 rows for an unparameterised call) and echoes
`fromDate` / `toDate`. A silently short window drops a boundary, the earlier block is extended
across it, and the result is a wrong rate with a correct-looking citation.

## Acceptance criteria

- [ ] For every window searched for P0-16, record that the echoed range is the one asked for and
      that the row count is below the cap. The per-year counts in the candidates note are the
      starting evidence.
- [ ] A window that might have been truncated is split and fetched again (ADR 0017 budget: 60 NSE
      requests a run, 4 a minute).
- [ ] An unexpected response shape is a refusal, not something to parse around. A test pins this.
- [ ] Any circular found late is checked against the blocks it would change. A changed block goes
      to the owner as a proposal, not an edit.
- [ ] `scripts\windows\check.ps1` passes.
