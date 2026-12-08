# ADR 0011: NSE session calendar from exchange circulars; run lock and records

- Status: accepted
- Date: 2026-12-08

## Context
The daily run must know which sessions have completed. A wrong date means missed data or decisions
on a day the market was closed. NSE publishes each year's trading holidays as a circular and amends
it during the year.

## Decision
- `src/qp/data/nse_holidays.toml` holds the holidays and special sessions per year, each year with
  the circular numbers it was copied from. A year with no entry raises an error and alerts; dates
  are never assumed.
- The run takes an OS file lock (`filelock`, a new direct dependency) and records runs, steps and
  completed sessions in `state.duckdb`. A session is complete only when no built step failed.
- A session counts as complete after 16:30 IST.

## Consequences
- The owner adds next year's holidays when NSE publishes them (usually December) and adds any
  mid-year amendment. If forgotten, the run fails loudly from 1 January.
- Sessions processed before a step exists are not re-run for it; each data ticket backfills its own
  history.
- The Eco switch is the file `eco.flag` in the data folder until the mode agent (P2-09) writes it.

## Alternatives considered
- A calendar library: a dependency whose Indian holiday data and amendments we cannot audit.
- Calling the NSE website at run time: fails when the site is unreachable or refuses scripts.
