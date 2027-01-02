# Proposal: the missing holdout rules (rules rewrite, build order step 3)

- Date: 2027-01-02
- Status: draft for Aryan. Needs owner mode to build. No code, config or ledger changed.
- Based on: rules rewrite step 6b, ADR 0026, and `holdout.py` as it is at the head of the P1-12
  stack (#77), not yet on `main`.

No holdout price was read to write this. It used file names, action-file dates and the code.

## Already decided (no change proposed)

- One look per strategy name, ever (ADR 0026).
- Only a passing `qp validate` run at default capital is opened. A qualified pass is not opened.
- Pass (step 6b): max drawdown at most 21% and Sharpe above zero after costs, tax and the T-bill
  rate, without ladder and kill, at the same capital. Stored sessions run from 2025-01-01 to at
  least 2026-12-31. A fail ends the candidate.

## Gaps between those rules and the code

| # | Gap | Proposed change (protected) |
|---|---|---|
| 1 | `open_once` returns numbers and records no pass or fail, so the rule could be read after seeing them | Put the rule in `config/validation.yaml` under `holdout` (`max_drawdown_max: 0.35`, scaled by `capital_share` as the walk-forward gate is; `excess_sharpe_min: 0.0`, strict). `open_once` computes the verdict and writes it to the ledger row. A look that ends with no result (a crash, or a refusal after the look is recorded) is not a pass |
| 2 | No minimum length is enforced, and the end date is whatever day the look happens | `holdout.end`, an exact date of 2026-12-31 or later, written at the freeze. Use sessions up to it only. Refuse, unspent, if the prices stop earlier or lack any date the Nifty 50 TRI has in the window |
| 3 | Sharpe uses a risk-free rate of 0 | See "The T-bill series" |
| 4 | An unfiled split or bonus in a single stock passes silently (ADR 0026) | See "Gap 4" |
| 5 | Only the last date of the action files is checked | Refuse, unspent, unless every year from `holdout.start` to `holdout.end` has its own action file, downloaded (per the manual-download record) after `holdout.end` |

The drawdown is measured from the last session before the holdout, so an earlier peak is ignored.
No change is proposed.

### Gap 4: unfiled splits in single stocks

The look cannot be repeated, and a crash can look like a split, so refusing after reading would burn
the look on a real market fall.

- **Proposed:** inside the look, list every unexplained one-day move beyond 25% in any stock of the
  universe (not only those held: a missed split also changes what is bought). Show the list and
  **no metrics**. Aryan records a ruling on each against the exchange notice. Only then are the
  numbers and the verdict shown. Any move ruled a real unfiled split means **not a pass**, with no
  rerun.
- **Resume:** the list and rulings are saved, and one resume is allowed, only with the same code
  fingerprint and input-data hashes. No metric reaches the ledger, MLflow or the console before
  every ruling is recorded.
- **Limits:** a split or bonus that moves the price less than 25% is not found. `quality.py`'s
  current detector (over 40%) would miss a 1:2 bonus.

## The T-bill series (waiting on Aryan since step 3 was written)

- **Proposed:** RBI 91-day T-bill auction cut-off yields, as an owner download. A yield applies from
  the session after its auction. Per session: `(1 + yield)^(1/252) - 1`. I have not checked the
  file's format or how far back RBI's download goes.
- **Charged on the whole book**, including the 40% a momentum-only account leaves idle (which earns
  nothing in the backtest). This is the stricter reading. Charging only the invested 60% is the
  alternative. It must be chosen before the look.
- Refuse, unspent, unless the series covers `holdout.start` to `holdout.end`. Record the file's
  hash in the ledger row, as the code fingerprint does not cover data.
- **Not proposed:** a constant rate. It is easy to pick one after the fact.
- The walk-forward Sharpe gate stays as it is (rewrite, group 3); the excess figure is shown beside it.

## A second look under a new name

ADR 0026 lets a new name with changed parameters have its own look, on the same window already
seen. **Proposed:** no. After any look, a successor is judged only on later data (forward paper).
The code cannot tell what counts as a successor, so this is a policy Aryan applies by hand.

## What Aryan needs to download before any look

Checked on 2027-01-02:

- Corporate actions: the newest ex-date in the files held is 2026-12-11. Download 2026 again, and
  2027. Today `open_once` would refuse on this (unspent).
- Nifty 50 TRI: the newest file stops at 2026-12-09, also too old.
- ETF splits or bonuses since 2025 that NSE does not file, each with its exchange notice.

## Not urgent

A look comes only after step 4 (practice), step 5 (freeze) and a passing step 6. None has happened.

## Decisions for Aryan

1. Yes or no to the five changes in the table.
2. Gap 4: the 25% list, and "a real split means not a pass".
3. The 91-day T-bill, charged on the whole book.
4. No new look for a renamed successor.
