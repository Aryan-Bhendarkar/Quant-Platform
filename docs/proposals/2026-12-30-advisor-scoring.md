# Let the morning advisor's picks be scored (owner mode)

**Why.** `pipelines/advisor.py` logs dated picks and has a tested `score` function, but scoring needs
live (2025-and-later) prices. Only modules listed in the protected `qp.validation.guard.OPERATIONAL`
may read them, so without this change the picks are logged and never scored.

**Change** (owner-mode session):

1. New `pipelines/advisor_score.py` that loads EQ opens and closes after the first pick's date with
   `qp.data.store.scan_prices`, adjusts them with `qp.data.corporate_actions.adjusted_prices`, calls
   `advisor.score` on every `reports/advisor/????-??-??.json` and rewrites
   `reports/advisor/scores.csv`. Run it as one more step of the news job.
2. In `src/qp/validation/guard.py`, add `"pipelines/advisor_score.py"` to `OPERATIONAL`.
3. In `tests/test_holdout.py`, add the same file where the uncapped modules are listed.

**Risk.** One more module can read the holdout period. It writes returns of named stocks to a file,
so the research agent must not be given `reports/advisor/` (see the self-improving plan).

**Until then** nothing is lost: every pick and its date is stored, and scores can be computed later.

**Applied** in P1-12 PR F (owner mode).
