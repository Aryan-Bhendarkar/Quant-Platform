# Proposal: decide how news data relates to the locked holdout

- Date: 2026-12-12
- Zone: protected (`config/validation.yaml`, rule 5 in CLAUDE.md). No change made.
- Needs: owner decision; an owner-mode session if the config changes
- Evidence: `docs/research/p0-07-news-source-evaluation-2026-12-12.md` section 9; ADR 0016

## Why

`holdout.start` is 2025-01-01 and research never loads data on or after it. P0-07 starts collecting
news and filings in December 2026. Every row it collects is therefore inside the holdout window.
Read literally, no research may load it: Phase 4 would have no news dataset to train or validate on,
and the point of starting early is lost. Logging itself is harmless (nothing loads it).

## Options

1. **Leave the config; news is holdout-only data.** News features can be used live and in paper,
   and in the one-time `open_once()`. They cannot be researched. Safe, but the P0-07 effort buys little
   before Phase 4.
2. **Keep the price holdout, and give news its own start date** (for example the day logging began,
   with a later holdout start for news that moves forward as data accrues). Needs a code and config
   change in the protected zone, and a careful statement of what stays unseen.
3. **Treat the first N months of news as research and lock the rest.** Same protected-zone change, with a
   fixed cut date chosen now, before anyone has looked at the data.

Recommendation: option 3 or 2, decided before the first row is loaded by any research code, with the cut
date written in the ledger. The owner chooses; I have not edited the config.

## Test

Whichever option: a leakage test that fails if a research loader returns a news row published after
the news cut date, plus a ledger row recording the decision.

## Decision (2026-12-13, under the owner's delegation)

**Option 1 for now: news is collected, not researched. No change to the gate file.**

This replaces the recommendation above. Options 2 and 3 let research train on news from 2027, but
the labels for that training are 2027 price outcomes, which lie inside the price holdout. Using
them would contaminate the one test that says whether any strategy is real. A news feature is not
worth that.

Revisit when the price holdout has been opened for a candidate and a later holdout start is set.
Until then the logger runs, and nothing loads its rows for research.
