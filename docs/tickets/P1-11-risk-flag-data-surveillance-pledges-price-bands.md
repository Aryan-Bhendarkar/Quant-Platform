# P1-11: Risk-flag data: surveillance, pledges, price bands, results blackout

- Phase: 1
- Status: todo
- Depends on: P0-10, P0-11
- protected: no
- Spec: docs/research/nse-website-features.md §2–3

## Goal

Feed the risk engine the exclusions that prevent avoidable losses.

## Acceptance criteria

- [ ] Parse daily `REG_IND` files: GSM stage, ASM (short/long term), ESM, high promoter encumbrance, IBC flags per security, point-in-time
- [ ] Price band changes and BE/BZ series flags, point-in-time
- [ ] Results calendar (board meetings) to build a 'results within N days' flag
- [ ] Flags exposed to the risk engine as read-only inputs; the risk rules themselves are a proposal for the protected `risk` module
- [ ] Backtests use the flags only from the date they were published

## Real-data check

- [ ] On a sample month, every stock under GSM/ASM/ESM is flagged on the right dates.
