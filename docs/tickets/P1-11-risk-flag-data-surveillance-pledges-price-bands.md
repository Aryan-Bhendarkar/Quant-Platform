# P1-11: Risk-flag data: surveillance, pledges, price bands, results blackout

- Phase: 1
- Status: review (partial)
- Depends on: P0-10, P0-11
- protected: no
- Spec: docs/research/nse-website-features.md §2–3

## Goal

Feed the risk engine the exclusions that prevent avoidable losses.

## Acceptance criteria

- [x] Parse daily `REG_IND` files: GSM stage, ASM (short/long term), ESM, the encumbrance >50% mark (no pledge percentage), IBC flags per security, Status != A, point-in-time (`qp.data.risk_flags`; one day held, 2026-12-08)
- [ ] Price band changes and BE/BZ series flags, point-in-time (BE/BZ/SM/ST/SZ series flags done from REG_IND; price BANDS not held: gap, needs the NSE price-band file)
- [ ] (GAP: no board-meeting data held; needs NSE forthcoming-board-meetings file) Results calendar (board meetings) to build a 'results within N days' flag
- [x] Flags exposed to the risk engine as read-only inputs through one entry point, `flagged_symbols` (`flags_at` is for reporting: a symbol absent from it is not proof of clear). It raises `FlagsUnavailable` when unknown: no snapshot, or the previous NSE session's missing; `UnknownSymbols` for a requested symbol absent from the snapshot; `UnknownFlags` for a flag name the snapshot did not carry. The risk rules themselves are a proposal for the protected `risk` module
- [x] Reading fails closed: every known column, `Status`, `Symbol` and `Series` required; duplicate headers and non-empty filler columns are errors; a blank cell is "unknown" and counts as flagged; `load` rejects rows and snapshots from different builds
- [x] Backtests use the flags only from the date they were published (usable from next session; leakage test)

## Real-data check

- [ ] (GAP: only 2026-12-08 held, not a month; 1 file needs ~20 owner downloads) On a sample month, every stock under GSM/ASM/ESM is flagged on the right dates.

## Gaps (2026-12-22)

- Only one REG_IND file is held (08-12-26). History and the nightly file need owner downloads.
- Price bands, pledge percentages (REG_IND only has 0/1 marks) and the results calendar are not held.
- `100` = not applicable and `0` = flagged are read from the file itself (BZ/SZ series count equals the `Under BZ/SZ Series` marks, 39); NSE's layout note was not available to confirm.
