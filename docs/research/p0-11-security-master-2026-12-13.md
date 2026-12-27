# P0-11 security master: evidence from the real files (2026-12-13)

Built by `qp data security-master` from the reference files filed under `A:\qp-data\raw\reference\`
(scrip master dated 2026-12-09), the pinned marketcalls and NSEDATA4ME copies, and
`prices_daily` read **only before 2025-01-01** (the holdout start). Output is in
`A:\qp-data\reference\security_master\` (`securities`, `symbol_history`, `name_history`, `links`,
`unresolved`, `first_day_report.csv`, `build.json`). No website was contacted.

## Bottom line

- The linking works and is conservative. **The ticket's real-data check fails:** 17.67% of
  2005-01-03 traded value is `unknown`, against a target of under 2%. Reason below. Nothing was
  guessed to hide it.
- `qp data security-master` runs in about 2 seconds.

## Counts

| Item | Count |
| --- | --- |
| Securities | 4,110 |
| of which have price rows | 3,960 (3,863 tickers in prices before 2025) |
| of which delisted with no price rows (on NSE's list, never in our EQ/BE/BZ data) | 150 |
| `symbol_history` rows / `name_history` rows | 4,678 / 4,153 |
| Securities with more than one ticker (rename chains) | 600 (509 with 2 tickers, 73 with 3, 11 with 4, 5 with 5, 2 with 6) |
| Status `active` (in the 2026-12-09 scrip master) | 2,988 |
| Status `delisted` (NSE delisted list) | 457 (307 matched to price rows, 150 not) |
| Status `merged` | 1 (HDFC, from `security_events.csv`) |
| Status `ended_after_cutoff` (last print at the end of readable data, not in the scrip master; ending is in the holdout period) | 51 |
| Status `ended_unexplained` (stopped trading, no evidence of why) | 613 |
| Securities with no ISIN | 152 |
| Securities with no name | 664 (ended tickers: no name in any file) |

Symbol-change rows: 1,130 distinct (old, new, date) after dropping rows whose old and new ticker
are the same (NSE `symbolchange.csv` and the marketcalls copy overlap on 1,077).
703 accepted, 427 rejected. Of the rejected, 405 name a ticker not in our price data (mutual-fund
series, bonds, pre-2005 listings): not an error, nothing to link. **22 were rejected because the
prices do not support the row** (the old ticker kept trading after the date, stopped months or
years before it, or the new ticker has no price rows) and are listed in `unresolved`. 590 more links come from a shared ISIN.

## The 2005-01-03 report (ticket criterion 3)

816 tickers traded on 2005-01-03. **458** of them are missing from today's scrip master
(`EQUITY_L` plus the ETF list). The ticket says 429. I could not reproduce 429: EQ-series only
gives 415 (EQUITY_L plus ETFs) or 419 (EQUITY_L only), all series gives 462 or 458. The ticket's
number probably came from a different scrip-master date. Figures below use 458.

| Class | Tickers | Share of 2005-01-03 traded value |
| --- | --- | --- |
| renamed (the chain ends at a ticker listed today) | 151 | 20.65% |
| merged | 1 | 0.25% |
| delisted (NSE delisted list) | 117 | 5.23% |
| **unknown** | **189** | **17.67%** |
| total missing from today's master | 458 | 43.80% |

(The other 56.2% is tickers that still exist under the same name.) The 189 unknown are 184
`ended_unexplained` (17.37%) and 5 `ended_after_cutoff` (0.30%).

**Why unknown is so large.** The delisted list covers only delistings NSE records as such
(compulsory, voluntary, liquidation), and the symbol-change list covers renames. A merger into
another company appears in neither. The biggest unknowns are almost all mergers or takeovers that
the downloaded files do not mention: IPCL (2.53%), BHARTISHIP (1.21%), SATYAMCOMP (1.11%),
ORCHIDCHEM, IDBIBANK, ANDHRABANK, WELSPUNGUJ, RANBAXY, HINDMOTOR, SHYAMTELE, ORIENTBANK, BANKPUNJAB.
The corporate-action files have a "scheme of amalgamation" note near the last print for only a
handful (about 0.9% of value in all), and I did not use them because "scheme of arrangement" can
mean a demerger where the parent keeps trading. I will not write "merged" for a ticker without a
named source.

**What would close it:** the top 41 unknown tickers by value account for all but 1.94% of the
unknown share (top 10 = 9.07%, top 25 = 13.85%). A hand-checked row per ticker in
`src/qp/data/security_events.csv` (event, last trade date, public source) is enough. That is an
owner or reviewed-research task, not something to fill from memory. The ranked list is in
`A:\qp-data\reference\security_master\first_day_report.csv`.

## Worked examples (real files)

**TISCO to TATASTEEL.** Security `Sdbe0be071a5d`.

| Ticker | valid_from | valid_to | Evidence |
| --- | --- | --- | --- |
| TISCO | 2005-01-03 | 2005-10-16 | last print 2005-10-14; symbolchange.csv row 17-OCT-2005 |
| TATASTEEL | 2005-10-17 | open | first print 2005-10-17; same row; ISIN INE081A01020 from the scrip master |

Name history (namechange.csv, 17-OCT-2005): "Tata Iron and Steel Co. Ltd." until 2005-10-16, then
"Tata Steel Limited". Resolved on 2005-06-01 `TISCO` gives the id and `TATASTEEL` gives nothing;
on 2005-10-17 it is the other way round. The security shown as of 2005-06-01 is named "Tata Iron
and Steel Co. Ltd.", not today's name. Prices carry no ISIN for TISCO (2005 bhavcopy), so the link
rests on the NSE row plus the price check (old ticker's last print 3 days before the date, new
ticker's first print on it).

**INFOSYSTCH to INFY.** Security `S0fedd0129c6a`. INFOSYSTCH 2005-01-03 to 2011-06-28, INFY from
2011-06-29 (symbolchange.csv 29-JUN-2011). The ISIN INE009A01021 is on both tickers (NSEDATA4ME's
ISIN history for the early one, the price rows for the later one), so there are two independent
pieces of evidence. Name "Infosys Technologies Limited" until 2011-06-28, then "Infosys Limited".

**HDFC (Ltd) merged.** Security `Saa9a135df3ba`, ISIN INE001A01036. Last print 2005-01-03 to
2023-07-12; status `merged`, `delisted_on` 2023-07-13, visible only from that date. It is **not**
linked to HDFCBANK: a merger is not a rename, and the two price histories stay separate. The
"merged" label comes from `src/qp/data/security_events.csv`, because none of the downloaded files
mention it. It is the only row in that file. The row applies only if the ticker's last print is
within 3 days of 2023-07-12 and the ISIN agrees (both tested).

**A three-hop chain.** RELCONS (2014-04-22 to 2019-10-29), NETFCONSUM (2019-10-30 to 2022-05-09),
CONSUMBEES (2022-05-10 on), one security, two symbol-change rows.

## What the build refuses to do

- 22 symbol-change rows contradicted by prices (listed in `unresolved`, kind `rename_rejected`).
- 2 delisted-list rows for tickers that kept trading after the stated date (`delisted_but_kept_trading`).
- 23 tickers that appear in today's scrip master with a listing date long after their old ticker
  stopped (a reused ticker or a relisting): not marked active, not linked (`ticker_reused_or_relisted`).
- Two tickers carrying the same ISIN while trading together are never merged
  (`same_isin_trading_together`; zero cases in the real data).

## Limits, stated plainly

- **Ticker reuse before 2011 is not detectable** when the ticker's price rows have no ISIN. The
  build treats one ticker as one company. Evidence it does not happen much: after 2011 every
  ticker with more than one ISIN switches ISIN within 26 days with no overlap (940 ISIN rows,
  455 tickers), i.e. a corporate action, not a reuse. 25 tickers fell silent for over 365 days
  before resuming; they are listed (`long_gap_possible_reuse`) and **not split**.
- `valid_from` of the first ticker is the first day in our data, so securities already trading on
  2005-01-03 carry `first_listed_censored = True` (`first_listed` is the earlier of that date and
  the scrip master's listing date).
- `first_listed` for a company with an ISIN reissue can come from the scrip master's listing date
  of the current ISIN. It is only a lower bound on "known to exist".
- Dates of rows that begin after 2025-01-01 (a rename or delisting in 2025 or 2026) come from the
  reference files, not from prices. They are present with `as_of` on their own date and are
  invisible to any query before it. No post-2024 price row was read.
- The cost of a wrong status: none for returns (this table only links histories), but
  `ended_unexplained` is not the same as "delisted": do not treat it as a delisting return.
- The unit tests prove the logic on made-up prices; only `test_real_files_link_the_pinned_renames`
  touches the real files, and it skips where they are absent.

## Leakage tests broken on purpose

Each filter below was removed in turn and `tests/test_security_master.py` run; every removal
turned at least one test red, and the file was restored (35 tests green).

| Removed | Tests that failed |
| --- | --- |
| `history_as_of`: the `as_of <= day` filter | `test_property_as_of_never_shows_a_later_end_or_a_later_security` |
| `_hide_future_end`: ends shown to earlier days | `test_the_end_of_a_ticker_is_hidden_from_days_before_it`, the property test |
| `securities_as_of`: status shown as final | `test_a_merger_is_invisible_until_it_happens` |
| `securities_as_of`: the `as_of` filter | `test_a_security_does_not_exist_before_it_first_traded`, the property test |
| `names_as_of`: the `as_of` filter | `test_a_later_name_is_not_in_the_name_table_for_an_earlier_day` |
| `resolve`: the `valid_from` test **and** `history_as_of`'s `as_of` filter together | `test_a_ticker_means_nothing_before_its_first_day`, the post-cutoff rename test, the property test |

Removing only `resolve`'s `valid_from` test, or only the name-selection `valid_from` test, changes
nothing: each is guarded twice (by the `as_of` filter as well). That is deliberate redundancy,
not an untested filter; the pairs above show both layers are covered.

## Quant review (fixed, numbers above unchanged after the fixes)

Fixed: a post-cutoff rename into an already-priced ticker is no longer linked; an ISIN link is
skipped through a ticker with a gap over 365 days (3 skipped); a delisting row applies only to the
chain's last ticker; the report treats a relisted ticker as missing, not current; `cutoff` can no
longer exceed the holdout start.

Open, not fixed: `security_id` hashes the first ticker and its first price day, so extending
prices backwards would change the ids of the 2005 cohort (needs an id registry); today's scrip-master
name and latest ISIN are shown for days before any recorded change; `ended_unexplained` becomes
visible the day after the last print although a halted stock can resume; the 45-day rename window
is wide where no ISIN backs the row; null turnover counts as 0 in the report.

## Added 2026-12-27: six mergers sourced from files already held

Source: each ticker's own "SCHEME OF AMALGAMATION" record (NSEDATA4ME `actions.csv`, a third-party
copy; IFGLREFRAC is also in the official NSE corporate-action file), and the ticker never trades
again after the session before the ex-date. That source does not name the acquirer, so
`into_symbol` is blank except for IFGLREFRAC. `delisted_on` is the record date.

The held NSE circular index also lists a suspension circular for each of the six (RANBAXY
NSE/CML/29253, CMC 30802, MAHINDUGIN 28355, BLUESTINFO 32470, IFGLREFRAC 35707, EXCELCROP 41958);
each row cites it. For IFGLREFRAC it also lists NSE/CML/36283 (2017-11-10), the listing of IFGL
Refractories Limited, earlier IFGL Exports Limited, under the scheme; with the official
corporate-action file naming IFGLEXPOR as IFGL Refractories Limited and its first price on
2017-11-14, the row sets `into_symbol` to IFGLEXPOR.

Measured in memory on the real files: unknown **17.67% to 17.07%** (189 to 183 tickers), merged 0.86%.
Under 2% needs about 39 more rows. The stored master changes only after `qp data security-master`.

What would close most of it: the cached NSE circular index lists a "Suspension of trading" circular
for many of the large ones (IPCL NSE/cmls/9471, BHARATIDIL NSE/CML/40025, SATYAMCOMP NSE/CML/23771,
ANDHRABANK NSE/CML/43860, ORIENTBANK NSE/CML/43819, SYNDIBANK NSE/CML/43823, and others). The
subjects give no reason and we do not hold the documents. Fetching them (a few dozen files, ADR 0017)
or an owner download would give the reason and, for mergers, the acquirer. The rows for IDBIBANK,
WELSPUNGUJ, SHYAMTELE, BANKPUNJAB, SRIADIKARI, ESSARGUJ and JINDVIJSTL have no circular match at all.
