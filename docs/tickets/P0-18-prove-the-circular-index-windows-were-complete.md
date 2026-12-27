# P0-18: Prove the circular index windows were complete

- Phase: 0
- Status: review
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

- [x] For every window searched for P0-16, record that the echoed range is the one asked for and
      that the row count is below the cap. The per-year counts in the candidates note are the
      starting evidence.
      Evidence: `docs/research/p0-18-circular-windows-2026-12-27.md` (2026-12-27). P0-16's responses were not saved, so each year was read
      again as two halves. "Below the cap" means under the 9,000-row limit: the 178 rows are the
      default seven-day answer, not a cap.
- [x] A window that might have been truncated is split and fetched again (ADR 0017 budget: 60 NSE
      requests a run, 4 a minute).
      No window looked truncated. Every year was still split into halves, and 2025 (4 fewer than
      P0-16) was also read whole: same 6,105. 45 requests. The splitter's test is
      `test_a_window_at_the_row_limit_is_split`.
- [x] An unexpected response shape is a refusal, not something to parse around. A test pins this.
      `test_a_row_of_an_unexpected_shape_is_refused_not_skipped` (new: such rows were skipped or read
      as empty) and `test_an_unexpected_shape_is_refused`.
- [x] Any circular found late is checked against the blocks it would change. A changed block goes
      to the owner as a proposal, not an edit.
      None found late: every candidate in these reads is in P0-16's list, so no proposal.
- [x] `scripts\windows\check.ps1` passes.
      2026-12-27: 1780 passed, 3 skipped.
