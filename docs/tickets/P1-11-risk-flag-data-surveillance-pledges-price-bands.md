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
- [ ] Price band changes and BE/BZ series flags, point-in-time (BE/BZ/SM/ST/SZ series flags done from REG_IND. Price bands captured by the daily run from 2026-12-31 (`qp.data.price_bands`); no earlier history, and nothing passes them to orders yet)
- [ ] (GAP: no board-meeting data held; needs NSE forthcoming-board-meetings file) Results calendar (board meetings) to build a 'results within N days' flag
- [x] Flags exposed to the risk engine as read-only inputs through one entry point, `flagged_symbols`, whose `asof` is the trade date, not the decision date (`flags_at` is for reporting: a symbol absent from it is not proof of clear). It raises `FlagsUnavailable` when unknown: no snapshot, or the previous NSE session's missing; `UnknownSymbols` for a requested symbol absent from the snapshot; `UnknownFlags` for a flag name the snapshot did not carry. The risk rules themselves are a proposal for the protected `risk` module
- [x] Reading fails closed: every known column, `Status`, `Symbol` and `Series` required; duplicate headers and non-empty filler columns are errors; a blank cell is "unknown" and counts as flagged; `load` rejects rows and snapshots from different builds
- [x] Backtests use the flags only from the date they were published (usable from next session; leakage test)
- [x] The daily run fetches `REG_IND` for the session and the one before it and rebuilds the flags (P1-11b, step `risk_flags`; URL from NSE's own All Reports listing, `nsearchives.nseindia.in/content/cm/REG_IND<ddmmyy>.csv`; one live download of 21-12-26 on 2026-12-22; the full daily run has not run with the step). A file is usable only from the session after the day we first had it, whatever made it late (404, server or network fault, refusal, laptop off); a flags fault never fails the daily run, but the step is recorded as `degraded`, not `ok` (also when an earlier day's file is still a 404), and the run's message says so
- [x] Files saved by hand: a day from before the nightly download began keeps its own date (history); a later day, or a second file for a day already held, is dated from when a run or `qp data flags` first saw it (`raw/surveillance/reg_ind/first_held.json`, with each file's SHA-256: a file overwritten in place is dated again). Do not delete that record: late files would be backdated
- [x] Revised files (`REG_IND<ddmmyy> (1).csv`, `REG_IND<ddmmyy>-<sha8>.csv`): a symbol flagged in any version in hand is flagged until the next day's file; one flagged in none is clear only if every version lists it, else `UnknownSymbols`; a file with fewer than 3,000 symbols, saved by hand or not, is an error; any other REG_IND-like name in the folder is an error

## Real-data check

- [ ] (GAP: only 2026-12-08 and 2026-12-21 held, not a month) On a sample month, every stock under GSM/ASM/ESM is flagged on the right dates.

## Gaps (2026-12-22)

- Only two REG_IND files are held (08-12-26, 21-12-26). New days arrive with the daily run; history still needs owner downloads. A session missed for more than one run is not asked again.
- `REG1_IND<ddmmyy>.csv` ("Surveillance Indicator New" in the same listing) is not fetched or read; whether it supersedes REG_IND is unchecked.
- Price bands, pledge percentages (REG_IND only has 0/1 marks) and the results calendar are not held.
- `100` = not applicable and `0` = flagged are read from the file itself (BZ/SZ series count equals the `Under BZ/SZ Series` marks, 39); NSE's layout note was not available to confirm.
