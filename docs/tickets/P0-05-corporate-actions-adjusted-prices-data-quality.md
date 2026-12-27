# P0-05: Corporate actions, adjusted prices, data quality

- Phase: 0
- Status: review (partial)
- Depends on: P0-04
- protected: no
- Spec: docs/architecture/system-spec.md §12

## Goal

Prices are adjusted correctly and bad data is caught before any strategy sees it.

## Acceptance criteria

- [x] `corporate_actions` table (splits, bonuses, dividends) with ex-dates
- [x] Adjustment factors applied point-in-time: no future PRICE or action changes a price at asof. Two disclosed exceptions that only route or rescale and carry no price information: renames dated after asof decide which company an old action belongs to, and later splits rebase old percent dividends to the face value of the day (11 dividends are rejected because of a later split with no usable ratio). Review of 2026-12-22 (verifier and risk reviewer): SAFE for backtesting.
- [ ] Quality checks (built; the missing-days check cannot be certified for 2005-2024, which have no holiday lists, so it is UNVERIFIED there): missing trading days, zero/negative prices, >40% one-day moves without an action, duplicate rows
- [x] `uv run qp data check` prints a report and exits non-zero on failure

## Real-data check

- [x] Known splits (HDFCBANK 2011, SBIN 2014, TCS 2018) show continuous adjusted series.
- [ ] The check passes on all history: it FAILS (1616 unexplained >40% moves of 2634, 548 clean-ratio inferred rows await owner confirmation (was 1728 and 624 before the rename fix, 2026-12-22); missing days cannot be certified for 2005-2024, no holiday lists).

## Note (2026-12-09, P0-04 verification)

NSE's corporate-action files miss some early events (WIPRO and ITC in 2005) and hold no ETF
actions (NIFTYBEES unit split). Reconcile the actions table with unexplained one-day price jumps
in raw prices; see `docs/research/p0-04-verification-2026-12-09.md`.

## Note (2026-12-21, review fixes)

- Percent dividends ("Dividend-45%") are converted at the face value on the ex-date, not the CSV's
  today's face value (today's divided by the later applied splits). 11 whose base is ambiguous
  (split in the same row, on the same day, or a later split with no ratio) are rejected, not guessed.
- "Fv RsXtorsY" is a split (BHARTIARTL 2009, ERAINFRA 2008 now continuous); "Fv Spl" with no ratio
  (NIRMA 2007) is a rejected split.
- `read_actions` returns only rows with ex_date before `holdout.start`; the built parquet keeps all.
- `adjusted_prices` is point in time only when called with the backtest's own `asof`.

## Note (2026-12-22, second verifier)

- CORRECTION to the 2026-12-21 note: percent dividends were NOT all at the ex-date face value.
  NSE files every action under the company's TODAY's symbol; an action dated before a rename was
  keyed by the symbol string while its prices (old symbol) and later actions were keyed by
  security id, so they never met. 147 to 151 split/bonus rows and about 2,470 dividends were
  affected (INFY 2006 bonus, PCBL 2018 split); 80 of 834 percent dividends before a later split
  were too small by the missed split factor. Fixed: an action is keyed by the security that owns
  its filed symbol (all spells of the master), the prices stay keyed point in time. After the fix an
  independent recomputation (today's face value / product of later applied splits of the same
  company) gave 0 mismatches on all 852 percent dividends that precede a later split. CORRECTED
  (2026-12-22, third verifier): that check shared the assumption it was meant to test (the CSV face
  value is today's), so it did not verify the claim "percent dividends are at the ex-date face value".
  The assumption is false for rows NSE left under an OLD symbol: they carry the face value then
  (SIGNETIND 2013-02-06 "Interim Dividend @ 12%" has CSV face value 10; the 10 to 1 split came in 2015;
  the table held Rs 12.0, the right figure is Rs 1.2). Such rows are now REJECTED, not rebased: a
  percent dividend whose CSV face value differs from the one on the newest row filed under the
  security's latest symbol (or, with nothing under the latest symbol, from the newest row of the
  security) is ambiguous (`dividend_rejected_face_value`). On the real data that is 1 row
  (SIGNETIND); 7 percent dividends are filed under an old symbol, the 6 others (MROTEK, whose
  latest symbol UMIYA-MRO has no row) carry one constant face value of 5 and stay applied.
  A rupee dividend under an old symbol stays applied (COMPUAGE, AVANTI). `dividend_rejected_face_value`
  is now 18 (11 later split with no ratio, 6 split in the same row, 1 SIGNETIND). Limit: the reference
  face value comes from rows that yielded an action, not from every CSV row.
- Rename mapping is used from the whole security master, including renames dated 2025-2026
  (e.g. HEG to HEGAM, TATAMOTORS to TMPV): it names which company an action belongs to, no price.
  For the owner: this is holdout-period information about corporate structure.
- For the same reason a dividend before 2025 is rebased with splits dated 2025 or later (the face
  value in the CSV is today's). That is holdout-period INFORMATION about corporate structure (no
  price data); stated here explicitly for the owner. The prices themselves stay point in time.
- Two splits that were dropped silently now apply (CASTEXTECH 2005-09-08 "Spl Rs10-Rs2", its
  20% dividend in the same row is rejected as ambiguous; BSOFT 2007-01-04 "Spl-Rs 5/ To 2/").
  Any row with a split word, two face values and no readable ratio is a rejected split (0 on
  the real data at this date).
- 46 applied dividends share an ex-date with an applied bonus (`dividend_on_bonus_exdate` in the
  build report). Whether the dividend is per pre-bonus or per post-bonus share is UNVERIFIED: the
  total-return factor uses the pre-ex close, correct only for a per-pre-bonus-share dividend; 42
  of them have prices around the ex-date, too few and too noisy to tell (std error 1.7 percent
  against a 0.7 percent difference between the two readings).
- Additive dividend parts ("Div-Rs.15 + Spl-Rs.20", "Fin-15% + Spl-15%") are summed. CORRECTION
  (third verifier): `dividend_partial` (5 on the real data) never counted a '+' row; the 5 are REIT/InvIT
  or slash-separated rows (GDL 2010, OSEINTRUST x2, MINDSPACE x2). Parts worded Ad/Additional, Gld
  Jub, Silver Jubilee, One Time, First/Second Interim, Sp, Fn and a parenthesised wrapper were skipped
  silently and the dividend under-counted (BATAINDIA 2008 1.5 -> 2.0, M&M 2005 10 -> 13, MOLDTKPAC 2016
  1 -> 2, DEEPAKFERT 2005 2.5 -> 3, RAMCOCEM 2008 10 -> 20, GICHSGFIN 2014 5 -> 6). Now these are
  summed, and a '+' part with a money figure that is not summed (and is not a split, bonus, rights or
  similar) counts in `dividend_partial`. Sweep of all 137 '+' dividend rows: 137 fully summed, 0
  partial, 0 rejected. SHREECEM 2014-08-28 ("Second Interim Rs 12 + First Interim Rs 10, Purpose
  Revised") is SUMMED to 22: both are dividends and the row has one ex-date; but if the revision
  replaced rather than added the first, the true figure is 12 (UNVERIFIED, one row).
- `qp data check` and `qp data actions` pass the security master to the move explainer, so a jump
  in old-symbol prices is explained by an action filed under the new symbol: explained 906 to
  1018, unexplained 1728 to 1616, clean-ratio inferred 624 to 548.

- Symbol reuse: today's symbol_history has no symbol held by more than one security_id (0 of them), so
  the reuse guard in `_keyed` (the per-day and the owner `n == 1` filters) is a DEAD PATH on real data.
  It is now tested guard by guard (removing either alone turns a test red). Separately, DTIL 2008-2010 and
  DTIL 2015+ (Dhunseri Tea) are merged into one security_id in the security master (an upstream P0-04
  issue, outside this ticket).

## Known limits

- GULFPETRO / SAHPETRO bonus 2013-07-09: the BE-series price drifted down over 3 weeks (adjustment
  ratio 1.816); matched and applied. The price behaviour is not a keying bug.
- MOHOTAIND has no prices at its ex-date, so its action cannot be checked against a price.
- 46 dividends on a bonus ex-date: UNVERIFIED base (per pre-bonus or post-bonus share).
- Dividends on a split ex-date: the same ambiguity (not counted in the report).
- SHREECEM 2014 and the other additive rows are summed from the text; a revised purpose may replace
  rather than add.

## Review 2026-12-22 (PR #30, fresh verifier + risk/security reviewer)

- Verifier: SIGN-OFF with findings; risk reviewer: safe to merge. No existing test changed; 4 of 4 mutation spot-checks caught.
- Rule 5 question (owner: accept only if it does not harm backtests): the 2025-26 facts only rescale units and route old actions to the right company; no future price, return or signal reaches `adjusted_prices`. Tested at 5 asof dates (2008, 2012, 2016, 2019, 2022): every difference between the full and the truncated world was a routed pre-asof action (the truncated world is the wrong one); the only value-level dependence on later events is 11 rejected dividends (NIRMA, CORPBANK, MONNETISPA) and 1 (SIGNETIND), which only REMOVE data (total return of those stocks is understated by at most 1.1% and 4.1%). **Recorded as accepted on that basis.**
- Fixed after the review: CORPBANK 2015 split ('From Rs 10/- Per To Rs 2/- Per Share') was rejected; the regex now accepts a bare 'Per'. Stale `_keyed` docstring corrected.
- Known and unchanged: `adjusted_prices` needs a `volume` column; `big_moves` looks one day ahead only in the QC report; the reference face value may come from a CSV row dated after asof (SIGNETIND 2013).

## Note (2026-12-26, NIFTYBEES split, ADR 0022)

- The 10:1 split of 2019-12-19 is now a hand-recorded row
  (`src/qp/data/corporate_actions_recorded.csv`). Its record is third-party (NSEDATA4ME), not an NSE
  filing; merging is the owner's confirmation.
- Real data, in memory (`qp-data` not written): the row is applied, pre-holdout `inferred` rows go
  from 547 to 546, and NIFTYBEES `ma200_dist` and `ret_12m` have 0 nulls in the 260 sessions from
  2019-12-19 to 2020-12-31 (2020-03-23: -0.318 and -0.297).
- Owner, after merge: `uv run qp data actions`, then `uv run qp features build`.
