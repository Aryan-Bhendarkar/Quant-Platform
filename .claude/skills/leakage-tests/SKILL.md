---
name: leakage-tests
description: Use when adding or changing a feature, label, universe rule or strategy signal in this project, to write tests that fail if it can see the future.
---

# Leakage tests

The `quant-reviewer` agent reads the diff. This skill produces tests that run on every change.
Mark each with `@pytest.mark.leakage`. Write the test first and see it fail on a planted leak.

## Required tests

1. **Truncation invariance.** Compute with data up to t, then with data well past t. Every row with
   `as_of <= t` must be identical. Check several values of t, including month ends.
2. **Future poisoning.** Replace all inputs after t with absurd values. Output up to t must not move.
3. **Availability lag.** Each row's `as_of` is the time it became knowable, not the period it
   describes: a close after 16:30 IST that day; results and filings from their publication time.
4. **Next-open fills.** A decision made on session t never fills at a price from session t.
5. **Point-in-time universe.** A stock that left the index appears before it left; one that joined
   later does not appear before it joined.
6. **Corporate actions.** An adjustment announced after t must not change what was known at t.

## Where leaks hide

Negative shifts, centred or forward-filled windows, scaling or ranking fitted on the whole history,
joins on date without `as_of`, deduplication that keeps the latest revision, and train/test splits
without purging and an embargo.

## Done when

`uv run pytest -q -m leakage` passes, and you have shown that at least one test fails when a leak is
introduced on purpose. Paste both results.
