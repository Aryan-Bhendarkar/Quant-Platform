# P0-11: Security master: permanent IDs across renames and delistings

- Phase: 0
- Status: todo
- Depends on: P0-10
- protected: no
- Spec: ADR 0014 §5

## Goal

One permanent `security_id` per company, so a 2005 symbol and today's symbol are one history.

## Acceptance criteria

- [ ] `securities(security_id, isin, name, first_listed, delisted_on, status)` and `symbol_history(security_id, symbol, series, valid_from, valid_to, source)`
- [ ] Built from EQUITY_L, the delisted list, the symbol-change list, and the ISIN/symbol-history tables shipped with the third-party datasets
- [ ] Report classifying the 429 symbols from 2005-01-03 missing in today's scrip master into renamed / merged / delisted / unknown, with counts and traded-value share
- [ ] Unit tests: TISCO→TATASTEEL, INFOSYSTCH→INFY, HDFC (Ltd) ends 2023-07-12 as merged

## Real-data check

- [ ] Fewer than 2% of 2005-01-03 traded value is left as `unknown`.
