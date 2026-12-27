# P0-06: Point-in-time index membership

- Phase: 0
- Status: in review (real-data check against NSE lists open: owner downloads, see Evidence)
- Depends on: P0-04
- protected: no
- Spec: docs/architecture/system-spec.md §12; CLAUDE.md rule 2

## Goal

Backtests use the stocks that were actually in Nifty 50 / Nifty 200 on each date.

## Acceptance criteria

- [x] `universe_membership(index, symbol, from_date, to_date)` built from NSE index change notices / historical constituent files (marketcalls reconstruction of NSE press releases, not NSE files directly; `reference/universe_membership.parquet`, `to_date` exclusive)
- [x] `qp.data.universe(index, date)` returns that date's members (raises outside coverage and for NIFTY_200)
- [x] Test: member count is 50 / 100 on 20 random dates (200 not possible: Nifty 200 is not in the dataset; documented extras excluded)
- [x] `universe()` refuses a day on or after `holdout.start` unless the caller passes
      `allow_holdout=True` (CLAUDE.md rule 5). Five leakage tests; three of them fail when the
      guard is defeated. The boundary is read from `config/validation.yaml`, not hard-coded.

## Real-data check

- [ ] Membership on 3 dates matches NSE's published lists for those dates. **Not done, no longer
      blocked.** It was blocked because the project forbade any automated request to
      niftyindices.com; **ADR 0017 (2026-12-12) lifted that** — the three press releases in
      `docs/owner-downloads.md` section E are three requests at 4 a minute. Run it as soon as the
      ADR 0017 branch is merged, through `qp.data.nse_web.nse_transport()`. This is the only
      check that tests the table against NSE itself rather than against the dataset's own
      internal consistency, so it matters more than the ticked boxes above.

## Note (2026-12-09, ADR 0014)

Reduced scope: import the `marketcalls/india-index-pit-universe` lists (2015 onward, data only)
and NSE index press releases, and use them as the cross-check for P0-15's liquidity universe.
The backtest universe itself comes from P0-15.

## Evidence (2026-12-12)

- Dataset commit `10bd1e25f93327b8b2d5f199ffcdc23bfe4c9b97`; `qp data universe download` then `build`.
- Exactly 50 / 50 / 100 / 500 members on every day 2015-01-01 to 2026-12-02 (NIFTY_50, NEXT_50, 100,
  500), extras excluded. Table matches the dataset's 144 month-end lists per index.
- 20 random sessions: every Nifty 50 / 100 member has an `EQ` price row that day (0 missing).
- Leakage tests (`-m leakage`): five new; each fails when `from_date` is ignored or exits are dropped.
- Details and gaps: `docs/research/p0-06-membership-check-2026-12-12.md`.

## Check against NSE Indices press releases (2026-12-13)

Releases of 2017-08-28, 2020-08-20 and 2024-08-23, comparing `universe()` on the day before and the
day of each change (418 checks).

| Index | 2017-09-29 | 2020-09-25 | 2024-09-30 |
| --- | --- | --- | --- |
| Nifty 50, Next 50, 100 | match | match | match |
| Nifty 500 | 2 mismatches (RELCAPITAL not a member before; MFSL already one) | all listed changes match; 5 other swaps the same day are not in this release | 1 mismatch (IDEA stays; PRSMJOHNSN leaves instead) |

The Nifty 500 differences are unexplained. A later correcting release could account for them; none
has been checked. The real-data box stays unticked because this compares changes, not full lists.
The same releases list Nifty 200 changes, which is a source for the history P0-08 needs.

## Check against NSE Indices press releases, all changes both ways (2026-12-27)

Six releases: the three of section E (already held) plus three later ones the dataset cites,
fetched through `nse_transport()` (3 requests, no refusal). For each effective date, the release's
adds and removes were compared with `universe()` on the day before and the day itself, both ways
(219 changes, Nifty 50, Next 50, 100, 500).

- 2017-09-29, 2020-09-25, 2024-09-30: all match once the later releases are applied (2020-09-25
  apart from the two names below). In 2017 the
  Tata Motors DVR line shows only with `include_extra=True` (documented extra).
- The earlier mismatches are explained: RELCAPITAL to MFSL moved to 2017-09-05 (29 August
  release); IDEA's 2024 exclusion was revoked and PRSMJOHNSN went instead (25 September release);
  the other 2020 swaps come from the 7 September release.
- **One unresolved difference:** that release makes ASAHIINDIA out / JTEKTINDIA in effective
  2020-09-14; the table has it on 2020-09-25 (two Nifty 500 names, 9 sessions). This is not proven
  to be a table error: the held circular index lists "Cancellation of Shifting to Z Category" on
  2020-09-10 (NSE/CML/45662) and 2020-09-11 (NSE/CML/45669), and ASAHIINDIA stays in EQ from 9 to
  28 September. We hold only the subjects, not the documents. Table unchanged.
- The box above stays unticked: releases give changes, not full member lists. The dataset was built
  from these releases, so this checks its transcription, not an independent source.
