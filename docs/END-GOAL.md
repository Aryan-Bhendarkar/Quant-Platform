# End goal

Decided by Aryan on 2026-12-30.

1. **The platform.** In Aryan's words: "our focus should be beat or compete with top traders in the
   world and HFT firms with returns with paper money". Our reading: returns are measured after costs
   and tax, on daily prices. This is an ambition, not a forecast; no edge has been shown yet, and
   speed-based HFT strategies are out of reach here. Real money is not being planned for now.
2. **A research paper built from the same platform:** "Do AI quant agents find anything real in an
   emerging market?"

## The condition

Aryan accepted the paper "only if it wont hamper performance of our platform and along the way in
what we want to acheive".

Our reading of that condition, not Aryan's words:

- The platform comes first. Where the two compete for time or design, the paper waits.
- Paper work never changes or slows the trading pipeline: daily run, signals, risk, orders.
- **Paper code stays outside `src/qp` and `config`,** or on a branch not merged while a candidate is
  in validation, holdout or gate paper. A validation pass is tied to a fingerprint of those folders,
  so even unused code there would void it.
- The survivor-only switch and the planted-edge harness are research-only. The live path cannot
  turn them on, and their data and outputs stay in their own folder. The platform's survivor-only
  gate is not loosened.
- **Paper-only experiments are counted apart from the platform's trials,** because the deflated
  Sharpe bar rises with every trial. But any strategy that is, or later becomes, a platform
  candidate (the persona strategies included) is run through `qp validate` and counted in the
  platform ledger, and the paper quotes that result. If a paper experiment leads to a candidate, all
  the trials behind it are added to the platform count first.
- **A separate paper ledger is an exception to CLAUDE.md rule 4.** It needs Aryan's explicit
  approval, a rule change, and its own ledger file and MLflow store. Until then no paper experiment
  runs.
- Paper experiments use data before the holdout only, and never run while the daily run runs.

## The paper

| Part | Question |
|---|---|
| Survivorship test | Run the same AI agent on NSE data with and without dead companies. How much do the missing ones inflate what it finds? |
| Planted-edge test | Plant a known edge inside real NSE prices. How often does our gate find it? This shows what size of edge, of the planted kind, the gate can detect with this much data. |
| Baselines | The persona strategies, IIM Ahmedabad's Indian factor portfolios, buy and hold |

It reuses the platform's data and backtest code. The backtest refuses survivor-only data, so that
run needs its own research runner.

- **Starts** after the momentum verdict (rules rewrite build order step 6, or 6b if reached), pass
  or fail, and only while it takes no time from the later steps. The exact point is Aryan's choice.
- **Limit:** an AI agent may remember past prices and which companies failed. Results are not
  evidence of a tradable edge; the paper must control for this (masked names and dates) or say so.

- **Venue:** arXiv before placements, then ACM ICAIF 2027. Its 2027 deadline is not announced here;
  the 2026 one was reported as 9 August (not checked in this repository).
- **What is released:** code and rebuild scripts, not raw NSE prices. Check NSE's data terms before
  releasing anything derived from them.
- **Novelty is unverified.** Related work found so far does not cover this for India; search again
  before writing.
- **A negative result is a result.** It is reported with the number of trials behind it.
