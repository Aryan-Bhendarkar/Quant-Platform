# ADR 0022: Hand-recorded corporate actions for what NSE's files do not carry

- Status: proposed
- Date: 2026-12-26

## Context
NSE's equity corporate-action files hold no ETF actions. The NIFTYBEES 10:1 split of 2019-12-19
was only `inferred` (never applied), so features crossing it are null and the index trend filter
has no view for 252 sessions, including March 2020.

## Decision
A tracked file, `src/qp/data/corporate_actions_recorded.csv`, holds actions no filed NSE file
carries, each with its evidence (the pattern of `security_events.csv`). `qp data actions` parses
them like NSE rows and applies a split or bonus only if the stored close moved by that factor
(5 percent) on that ex-date and the security has no other applied split or bonus within 10 calendar
days. This is checked before percent dividends are rebased, and a rejected recorded row rescales
none. `as_of` is the ex-date, as for NSE rows. `inferred` rows stay unapplied.

The first row rests on a third-party record (NSEDATA4ME `data/actions/actions.csv`), not an NSE
filing. Merging this ADR is the owner's confirmation of that row.

## Consequences
- An NSE row for the same event usually replaces the recorded one: an identical row drops as a
  duplicate, a different figure of the same kind on the same ex-date rejects both, and another
  applied split or bonus within 10 days rejects the recorded row. It does not replace it when:
  - the parser cannot read the NSE wording (that row is rejected or ignored, so the recorded row,
    shown by the prices, stays applied);
  - the NSE rows within those days have the same factor (rows of one date multiplied) and the
    stored closes do not show it on their dates while they do on the recorded date. The NSE rows
    are then rejected as misdated. This reads closes up to the later of the two dates, so the table
    holds a correction a run made between the two dates could not yet have known.
- A new row is a reviewed code change.

## Alternatives considered
- Apply `inferred` rows: a price jump alone is a guess, and it reads the next day's price.
- Import all of NSEDATA4ME's actions: unverified, and its overlap with NSE rows is unchecked.
- Wait for an NSE file: best evidence, but none is on disk.

## Addition, 2026-12-27: listed demergers (feature version v4)

The price rule of the feature store nulls a window only across a large one-day move, so most
demergers passed it. `qp data actions` now keeps each demerger NSE's files list as a `demerger` row
with status `listed` (from EQ, BE and BZ rows only: a bond of the same company can carry another
ex-date). No price is adjusted. `adjusted_prices` marks the first trade from the ex-date and
features v4 are null over every price window that crosses it.

Counted on 2026-12-27 from the files and prices then held, before the holdout only, EQ, BE and BZ
rows, with a company followed across renames by its security id. A "move" is the adjusted close of
the first trade from the ex-date over the one before it.

| Count | Basis |
| ---: | --- |
| 84 | listed demerger rows with an ex-date before the holdout |
| 83 | of those, with a trade both before and from the ex-date (76 companies; MEGH 2021 has not) |
| 8 | of the 83, moves the price rule already caught (9 on unadjusted closes: AHLEAST 2022) |
| 9 | of the 83, moves above x0.97: a fall under 3 percent, or a rise (4 of the 9 did not fall) |
| 278,125 | stored `ret_12m_skip1` values of the 76 companies, all years, without this rule |
| 15,001 | of those, null with it (`ma200_dist`: 12,626 of 282,545; `ret_1m`: 878 of 298,264) |

- Cost: a demerger, however small, removes the share from 12-month features for a year.
- Not covered: demergers no filed row names, and rights issues.
- The action table carries a format mark, and `qp features build` refuses one without it. After
  this change run `qp data actions`, then `qp features build`.
