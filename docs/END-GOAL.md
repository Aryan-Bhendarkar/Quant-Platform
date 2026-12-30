# End goal

Decided by Aryan on 2026-12-30.

1. **The platform:** the best after-cost, after-tax paper performance on NSE it can show honestly.
   Real money is not being planned.
2. **A research paper built from the same platform:** "Do AI quant agents find anything real in an
   emerging market?"

## The condition

Aryan accepted the paper "only if it wont hamper performance of our platform and along the way in
what we want to acheive". So:

- The platform comes first. Where the two compete for time or design, the paper waits.
- Paper work never changes or slows the trading pipeline: daily run, signals, risk, orders.
- The survivor-only switch and the planted-edge harness are research-only modes. Code on the live
  path cannot turn them on, and their data and outputs stay in their own folder.
- **Paper experiments do not count in the platform's trial ledger, and never pick a strategy for
  it.** The deflated Sharpe bar rises with every trial, so a shared count would raise the platform's
  pass mark. Each experiment is still logged, in a separate paper ledger. That ledger needs an
  owner-mode change (the trial log is protected), and no paper experiment runs before it exists.
- Paper experiments use data before the holdout only, and never run while the daily run runs.

## The paper

| Part | Question |
|---|---|
| Survivorship test | Run the same AI agent on NSE data with and without dead companies. How much do the missing ones inflate what it finds? |
| Planted-edge test | Plant a known edge inside real NSE prices. How often does our gate find it? This separates "no edge" from "too little data". |
| Baselines | The persona strategies, IIM Ahmedabad's Indian factor portfolios, buy and hold |

It reuses the platform's data, backtester and trial logging code.

- **Venue:** arXiv before placements, then ACM ICAIF 2027. Its 2027 deadline is not announced here;
  the 2026 one was reported as 9 August (not checked in this repository).
- **What is released:** code and rebuild scripts, not raw NSE prices. Check NSE's data terms before
  releasing anything derived from them.
- **Novelty is unverified.** Related work found so far does not cover this for India; search again
  before writing.
- **A negative result is a result.** It is reported with the number of trials behind it.
