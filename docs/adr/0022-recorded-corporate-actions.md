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
- An NSE row for the same event replaces the recorded one: an identical row drops as a duplicate,
  one dated or worded differently within 10 days rejects the recorded row, and a different figure
  of the same kind on the same ex-date rejects both.
- A new row is a reviewed code change.

## Alternatives considered
- Apply `inferred` rows: a price jump alone is a guess, and it reads the next day's price.
- Import all of NSEDATA4ME's actions: unverified, and its overlap with NSE rows is unchecked.
- Wait for an NSE file: best evidence, but none is on disk.
