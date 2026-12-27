# P0-11: Security master: permanent IDs across renames and delistings

- Phase: 0
- Status: in review
- Depends on: P0-10
- protected: no
- Spec: ADR 0014 §5

## Goal

One permanent `security_id` per company, so a 2005 symbol and today's symbol are one history.

## Acceptance criteria

- [x] `securities(security_id, isin, name, first_listed, delisted_on, status)` and `symbol_history(security_id, symbol, series, valid_from, valid_to, source)` (plus `as_of`, `status_from`, `evidence`, and a `name_history` table; `valid_to` is inclusive)
- [x] Built from EQUITY_L, the delisted list, the symbol-change list, and the ISIN/symbol-history tables shipped with the third-party datasets (NSEDATA4ME `isin_symbol_map.json`; marketcalls `symbol_renames.csv`)
- [x] Report classifying the 429 symbols from 2005-01-03 missing in today's scrip master into renamed / merged / delisted / unknown, with counts and traded-value share (the count on today's files is 458, not 429; see `docs/research/p0-11-security-master-2026-12-13.md`)
- [x] Unit tests: TISCO→TATASTEEL, INFOSYSTCH→INFY, HDFC (Ltd) ends 2023-07-12 as merged

## Real-data check

- [ ] Fewer than 2% of 2005-01-03 traded value is left as `unknown`.
  Not done: 17.67% is `unknown` (189 of 458 tickers), not under 2%. The downloaded files record
  renames and NSE delistings but not mergers; resolving the top 41 unknown tickers by value would
  get under 2%, and each needs a sourced row in `src/qp/data/security_events.csv`. Not guessed.

  2026-12-27: six rows added from records held locally (RANBAXY, CMC, MAHINDUGIN, BLUESTINFO,
  IFGLREFRAC, EXCELCROP). Now **17.07%** unknown (183 tickers); about 39 more sourced rows are
  needed. Still unticked. See the research note.
