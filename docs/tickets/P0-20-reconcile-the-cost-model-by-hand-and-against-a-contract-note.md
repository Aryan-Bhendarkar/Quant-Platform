# P0-20: Reconcile the cost model by hand and against a contract note

- Phase: 0
- Status: review
- Depends on: P0-16
- protected: owner-mode (upgrading a block's `verification` edits `config/costs.yaml`)
- Spec: ADR 0015; ADR 0019; `config/validation.yaml` `must_include_periods`

## Goal

One priced trade in each gate window agrees with the cited circulars to the paisa, and a real
contract note either confirms the model or corrects it. Moved from P0-16's Real-data check.

## Acceptance criteria

- [x] Price one trade in each `must_include_periods` window (2008-09, 2020, 2022) and reconcile the
      breakdown by hand against the cited circulars. Paste the arithmetic in the PR. P0-16's notes
      say 2022 was done in PR #18; check that record exists, and do 2008-09 and 2020.
      Done 2026-12-28: `docs/research/p0-20-cost-reconciliation-2026-12-28.md` (PR #18 held no
      reconciliation, so all three were done). Lines with an assumed rate or no saved document are
      listed there as not reconciled. The arithmetic still has to be pasted in the PR.
- [ ] If the owner has a contract note from any backfilled year, reconcile against it and upgrade
      that block from `unverified` to contract-note-verified. Optional: it waits on the owner.
- [ ] A contract note for a LIQUIDBEES sale, if one exists, settles the nil STT (ADR 0019).
- [x] A difference found is a proposal in `docs/proposals/`, not a silent edit.
- [x] `scripts\windows\check.ps1` passes.
