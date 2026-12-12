# P0-06 index membership: what was checked, 2026-12-12

Source: `marketcalls/india-index-pit-universe` at commit
`10bd1e25f93327b8b2d5f199ffcdc23bfe4c9b97` (MIT, data only), retrieved 2026-12-12 with
`qp data universe download`. Table built with `qp data universe build`. Indices held:
NIFTY_50, NIFTY_NEXT_50, NIFTY_100, NIFTY_500, 2015-01-01 to 2026-12-02. **NIFTY_200 is not in
the dataset**; `universe("NIFTY_200", ...)` raises.

## Checked here (by our code, on the real data)

- Every day from 2015-01-01 to 2026-12-02, excluding the dataset's flagged extras (zero-price
  demerger placeholders and the Tata Motors DVR line): exactly 50 / 50 / 100 / 500 members. Zero
  exceptions on every calendar day; `qp data universe build` now asserts this and refuses a
  table that fails it. With extras, counts reach 51 on 23 month-ends (documented
  transition days: Jio Financial 2023, ITC Hotels 2025, Tata Motors and HUL demergers, DVR
  2016-17).
- The built table reproduces the dataset's own 144 month-end lists for each index, symbol by
  symbol, as traded then. This is a self-consistency check of our parsing and ticker-rename
  splitting, not an independent one: both come from the same change notices.
- Every spell start and end matches an add or remove notice for that same stock on that date (or
  is the index start). The build refuses otherwise.
- 20 random sessions between 2015-03-20 and 2024-08-26 (all before the holdout start): all
  members of Nifty 50 and Nifty 100 on those dates have an `EQ` row in `prices_daily` that day.
  Zero missing. This checks the ticker mapping (renames, delisted names) against official
  bhavcopy rows; it does not prove membership.

## NOT checked

- **Membership on 3 dates against NSE's published lists: not done.** Claude may not download from
  niftyindices.com, and the NSE MCP index tool was denied in this session. The dataset states it
  matched 33 archived official Nifty 50 lists (33 MATCH, 2 STALE_FILE_MATCH, no DIFF), and 10 for
  Nifty 100, 11 (plus 1 stale-file match) for Nifty 500: that is the author's claim, which we have not reproduced. Owner
  downloads for three dates are listed in `docs/owner-downloads.md` section E.
- Point-in-time knowledge: spells open on the effective date, never earlier than the
  announcement, so a query for D sees no change that took effect after D. The dataset was built in
  2026 by rolling back from the 2026-12-02 official list; announcements later revoked were dropped.
  Whether any pre-2026 list the author used was itself revised after the fact is unknown.
- Nifty Next 50 / 100 / 500 were only count- and self-checked, not tied to any official list.

## Caveats from the quant review

- `is_extra` comes from the dataset's month-end flags plus the `DUMMY` prefix, so a very short
  spell with no month-end flag is not marked extra. Some flagged names (Tata Motors DVR, ENRIN,
  ABLBL, RAYMONDREL) did trade; the default `universe()` hides them to keep nominal counts.
  Price joins and P0-15 must use `include_extra=True` where they need every tradable name.
- `universe()` has no holdout guard: membership is not price data, but spells from 2025-01-01
  on (232 of them) reveal index changes inside the locked window. P0-15 and P0-08 must clamp the
  dates they ask for to before `holdout.start`. A guard in `universe()` itself needs a protected
  holdout API, so it is left for a proposal.
- Renames use NSE's symbol-change list keyed on the old ticker only; closed spells are not checked
  against `prices_daily` over their whole life (only 20 sessions, Nifty 50 and 100).
