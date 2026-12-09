# P0-13: Verification against official files and NSE MCP

- Phase: 0
- Status: todo
- Depends on: P0-12, P0-14
- protected: no
- Spec: ADR 0014 §2, §3

## Goal

Prove the imported history equals NSE's own files before any backtest uses it.

## Acceptance criteria

- [ ] `qp data verify-plan` writes `docs/owner-downloads-verification.md`: 60 dates (2–3 per year plus split/demerger/bank-merger dates) for the owner to download by hand
- [ ] `qp data verify` compares every EQ row on those dates (raw close, open, high, low, volume) with the imported history; tolerance ₹0.01 and 1 share
- [ ] Also compares 50 random symbol-months after 2021-12-09 with NSE MCP `get_stock_history` (series `EQ` only)
- [ ] Delisted check: SATYAMCOMP, RANBAXY, HDFC (Ltd), ANDHRABANK, SYNDIBANK, ORIENTBANK present to their last trading day
- [ ] Writes `docs/research/verification-report.md` and a `verified` flag per source-year; unverified years cannot feed a backtest

## Real-data check

- [ ] Report shows zero mismatches for every year, or lists the years replaced by manual official files.
