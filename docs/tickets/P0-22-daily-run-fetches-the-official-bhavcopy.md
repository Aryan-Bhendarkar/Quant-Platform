# P0-22: The daily run fetches the official bhavcopy itself

- Phase: 0
- Status: review
- Depends on: P0-04, P0-14, ADR 0017
- protected: no
- Spec: docs/architecture/system-spec.md §8 step 2; ADR 0013; ADR 0017; ADR 0020

## Goal

For each pending session, the daily run downloads NSE's official bhavcopy for that session and
the one before it (when not already held), so the stored closes are the official ones and
`nse_check` stops failing on SmartAPI's last-traded prices.

## Why this exists

On 2026-12-17 the nightly run failed on every attempt: SmartAPI's candle for 2026-12-11 held the
last traded price, not NSE's official close, for ASTRAMICRO (1794.0 against 1784.4) and BALUFORGE
(512.5 against 513.4). About 4 of 250 stocks differ like this on any day. The bhavcopy is the
record (ADR 0013), but the owner had to download it by hand. ADR 0017 now allows a few paced
requests, so this is one or two small files a night, not bulk history.

## Acceptance criteria

- [x] A step `official_bhavcopy` runs before `market_data`. For session S it wants the files for
      the session before S and for S. A day already in `prices_daily` or already in the inbox
      costs no request. A day held from a third-party source is left alone on purpose (the
      official file replaces it only through the owner's `qp data import`).
- [x] Every request goes through `qp.data.nse_web.nse_transport()` (4 a minute, one at a time,
      60 per run). No other NSE caller is added.
- [x] The file is saved to the inbox and imported with the existing `update_day`, so the existing
      rules apply (an official file never silently overwrites a different stored day).
- [x] A 404 means "not published yet": no error, the broker fallback and the next run cover it.
      Measured 2026-12-17: NSE answers 404 for a file not yet published. Today's file is not asked
      for before 18:00 IST (the same rule SmartAPI uses). If the first day of the two cannot be
      had (offline, budget spent, refusal), the second is not tried.
- [x] A refusal (401, 403, 429, 451) writes `nse_blocked.txt`, the same flag the news step reads;
      while it exists the step sends nothing. The run still finishes with the broker's prices and
      says so. Nothing clears it automatically (P0-19 will move it to one shared place).
- [x] A network error, timeout or dropped connection does not fail the run. A download we made
      that cannot be read is moved to `raw/nse/bad/` and asked for again next run. A file the owner
      put in the inbox that cannot be read, and a conflict with a stored day, fail loudly.
- [x] Tests: no request when the day is held; the right file name and order; 404 is quiet; a
      refusal writes the flag and stops later requests; a held flag sends nothing; the news step
      and this step see the same flag; a conflict fails the step.
- [x] `scripts\windows\check.ps1` passes (791 passed, 2 skipped).

## Real-data check

- [x] A run for a pending session makes at most 2 NSE requests. Measured 2026-12-17 into a scratch
      folder: 2 requests (2026-12-16 imported, 3,719 rows identical to the stored official day;
      2026-12-17 not yet published, 404). A repeat asks for 0 published days and 1 unpublished day
      per run until it appears.
- [x] Still to watch: the first real night with the step on, and `nse_check` passing for it.
      2026-12-17 19:30: the 12-17 file imported, run `status=0`. The closes of 12-17 later checked
      `sampled` (30 symbols, 0 mismatches). That same night's check, of 12-16, was `incomplete`
      (the bulk-quote lag problem noted in P0-24), not a mismatch.
