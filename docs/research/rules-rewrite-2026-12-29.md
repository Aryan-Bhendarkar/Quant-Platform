# Rules rewrite (version 3, 2026-12-30)

No code or config changed. Signed off by an Opus reviewer on 2026-12-30 (as a design, by reading; not an
approval of any code and no evidence of a trading edge). Aryan asked for review, iteration and then approval; protected
code changes still need an owner-mode session. Companion files: `open-decisions-2026-12-29.md`,
`self-improving-platform-plan.md`.

Amended 2026-12-30 with Aryan's decisions on capital and restarts (end of this file), and with the
sector coverage measured on the real list.

## The main finding

Three things stop paper trading today, and only one is a rule being too strict:

1. **Orders are not wired into the daily run.**
2. **Some rules cannot all be true at once** (group 1). These are defects.
3. **No stage exists for practising with an unproven strategy.**

Looser limits do not create profit. No edge has been shown yet: the trend filter failed four tests
(Sharpe, deflated Sharpe, perturbed Sharpe, drawdown), momentum has not been run on real data.

## One principle

Backtest, paper and live apply the same trading rules (CLAUDE.md rule 10). A separate practice
stage is added; limits are not loosened by mode.

## Practice paper

| | Practice | Gate paper |
|---|---|---|
| Purpose | Find bugs in orders, fills, reconciliation, kill switch | Prove a validated strategy |
| Needs a validation pass | No | Yes |
| Counts toward the paper gate or live | Never, except one kill-switch drill (below) | Yes |
| Capital | Rs 10 lakh | Rs 10 lakh |

**Practice never runs a candidate strategy on 2025-and-later prices.** Either replay pre-2025
prices, or trade a fixed dummy basket on live days. Replay takes sessions from price dates, closes
from stored official rows, and the missing-flag rule in fix 3. Injected losses test the ladder and
kill switch. A kill-switch drill on the frozen code satisfies `kill_switch_tested`. Practice keeps
its own data folder.

## Group 1: rules to change

1. **ETFs.** NIFTYBEES skips the sector requirement and stock cap, gets its sleeve's share as its
   cap, and ETFs leave the sector sums. LIQUIDBEES stays uncapped.
2. **Build plan** (replaces a one-day exemption). Each rebalance, first build or restart writes
   target quantities, valid 5 sessions and retried daily, in backtest and paper. Within a plan:
   planned names count toward the 15; buying up to plan is not averaging down; the 25% turnover
   limit is waived for a first build, a restart, or when under 15 names are held. At expiry,
   unfilled quantities lapse with an alert. Needed because sale money is not available to buy
   until the sale fills. A name sold by a stop, hard exit or forced exit leaves the plan and is not
   rebought before the next rebalance. Only names held, or with a planned quantity of at least 1,
   count toward the 15. A halt cancels the plan; a new rebalance replaces it. The restart waiver
   applies only after a halt that liquidated the book. A restart's build plan counts as a rebalance,
   so names sold by the kill may be bought again.
3. **Backtest uses the gate.** Missing surveillance history: allow the buy, count and report it;
   BE/BZ from the price series stays barred. Simulated restart: 21 sessions after a drawdown halt,
   peak reset. All validation gates are judged on the run without ladder and kill, made by passing
   current equity as the peak (the gate gets no off switch). The run with them is reported and used
   for tracking. Both are logged.
4. **Unlabelled shares.** Gate and portfolio construction both count them against every sector.
   Momentum validation does not run if any month's liquid universe is under 95% labelled. The NSE
   list of 2026-12-30 alone gave monthly coverage of 54% to 99.5%; dated rows for 313 securities it
   does not label (companies that left it, plus some older tickers; sources in
   `sector-override-sources.csv`) bring every month of 2005-2024 to 100%. Those labels come
   from secondary sources, mostly read as search summaries, not from NSE.
5. **Volatility target.** The same 15% target in the gate and the ETF sleeve backtest.
6. **Capital share.** Backtest, paper and live use the same `capital_share`. With 40% idle, the
   35% drawdown gate becomes 21% (35% x 0.60), and the index drawdown it is compared with is scaled
   by 0.60. The failed trend sleeve's 40% stays in cash in backtest, paper and live. LIQUIDBEES is
   held only in the momentum sleeve's defensive mode or after a kill.
7. **-15% rung.** Sell pro rata, rounding sells up, to half the running sleeves' total capital
   share (30% for momentum alone). Lifts at the first rebalance with drawdown under 12%, using a
   build plan. The 15-name minimum is suspended while active.
8. **Equity peak.** Resets to the last verified equity only when a halt includes `drawdown_ladder`.
   35% below the lifetime reference halts for a strategy review; a signed review resets that
   reference. The all-time peak is kept for reports. The lifetime halt is recorded as
   `drawdown_ladder` and liquidates; its restart needs the signed review and resets both the peak
   and the lifetime reference to the last verified equity. Any restart that resets the peak also
   clears the -15% rung.
9. **Which halts sell.** Only drawdown and manual halts liquidate; stale-data and reconciliation
   halts freeze. (A change: today they would liquidate too.)
10. **BE stocks** can be verified and sold.
11. **Unpriced holdings.** Unknown cause: last price less 35%, then zero after 21 sessions. BE/BZ:
    its own close. Known merger or demerger: last price, no cut. A traded but unverified close: last
    verified close. Other names keep trading. Caps count the stuck name at its full last price, and
    it keeps its last volatility estimate. With more than one unknown-cause name, or over 20% of the book: use last prices, stop buys, alert, and do not fire the
    drawdown kill on those marks. Kill exits may use the last verified close when today's is
    unverified.
12. **Forced exits** (kill, hard exit, -15% sell-down): limit 5% below the close, or the stock's
    band if tighter; if the band is unknown and the order is rejected, retry at 2%. Exempt from
    turnover.
13. **Ex-dates.** No order, forced exits included, whose trade date is that stock's ex-date.
    Rescaled stops remain.
14. **First start** runs before any order system is built. It needs a named person, and no journal
    events, orders or sessions, no halt marker and no state file. It writes its own event type.
15. **Tax in tracking.** The 2% tracking test compares both sides before tax; after-tax is shown
    beside it.

## Group 2: operating limits

| Limit | Now | New | Note |
|---|---|---|---|
| 25% daily turnover | All trades | Waived only for a first build, a restart after liquidation, or when under 15 names are held (fix 2), and for forced exits | Same in every mode |
| 10% stock, 30% sector, 15 names, 15% volatility, ladder -10/-15/-20 | | Unchanged | |
| Restart after a kill | Person, post-mortem, paper pass | Practice: person and a one-line reason | A restart with a written reason in the log does not count as a manual override. Gate paper and live otherwise unchanged; a second kill within 12 months forces a review. The paper pass is a practice replay, dated after the halt, that exercises every trigger of that halt and ends reconciled |
| News calls | 80 filing reads a day, plus one research note | 79 filing reads on a day the morning advisor has not yet spoken | The advisor is text only: it places, changes and cancels no order, and its code is finished before the freeze |
| Config delay, order error limit, catch-up limit | 24 h, 3, 5 sessions | Unchanged | |

## Paper capital

Closes on 2024-12-31, top 200 by traded value: median Rs 923, 75th percentile Rs 2,289, 90th
Rs 5,591, highest Rs 47,514. With equal weights and random picks of 25 (momentum picks may be
dearer):

| Account | Per name (60% / 25) | Of 200, too dear | Names filled | Sleeve invested | Fixed fees, round trip |
|---|---|---|---|---|---|
| Rs 25,000 | 600 | 125 | 9 | 30% | 5.9% |
| Rs 1 lakh | 2,400 | 48 | 19 | 64% | 1.5% |
| Rs 3 lakh | 7,200 | 13 | 23 | 83% | 0.6% |
| Rs 10 lakh | 24,000 | 1 | 25 | 94% | 0.3% |

- **Practice and gate paper: Rs 10 lakh** (Aryan, 2026-12-30: paper is for research results).
  Nearly every name fills, even at half exposure.
- **One protected paper-capital setting** (`capital.paper_capital_inr: 1000000`) is the default for
  the backtest, validation, the holdout and the paper account. It is needed: today the default is
  the Rs 1 lakh live ceiling, the holdout always runs at the default, and it only accepts a
  default-capital pass. The live ceiling is not raised.
- **Results at Rs 10 lakh do not carry over to a small account.** Any published or quoted figure
  states the paper capital.
- **Live starts small and later.** At Rs 25,000, today's `initial_live_capital_inr`, the strategy is
  not viable (under 15 names in about 99% of draws). Rs 1 lakh, today's ceiling, works poorly: about
  6 names missing and a third of the sleeve idle.
- **Before any live money:** a backtest at the live amount passes the same gates, then a paper run at
  that amount of at least one month with one rebalance, ending reconciled.
- **Live size is undecided and not needed now** (Aryan, 2026-12-30: focus on paper money). Freeze
  with the paper settings. It must be set before any live stage; it is in protected config, so
  setting it voids the pass and needs a new validation.

## Group 3: research honesty (keep)

Walk-forward Sharpe 0.6, max drawdown (see fix 6), beat the index on one measure; deflated Sharpe
0.95 with its variance floor; the trial ledger; the locked holdout with one look (write its missing
rules); costs, tax and slippage; the survivor-only gate; the paper gate of 6 months, 6 rebalances
and 2% tracking. The trend filter is recorded as failed, with no rescue rerun after these fixes.
Do not move the Sharpe gate to excess returns while keeping 0.6; show the excess-return figure
beside it, for the index too.

## Aryan's decisions (2026-12-30)

- Paper capital: Rs 10 lakh for practice and gate paper. Live: small, later (see Paper capital).
- A restart with a written reason in the log does not count against `manual_overrides_allowed: 0`.
  Only the restart is exempt: a manual halt, other than the kill-switch drill, still counts, because
  it sells the book (our reading of the decision, not Aryan's words).
- 2026-12-31, on fix 11: unchecked closing prices alert and are fetched again automatically, with
  no halt. Still unchecked after 5 trading days: no new buys, nothing sold, until they are checked
  (ADR 0027).
- Live money is not being planned for now. The live starting amount is undecided.

## Build order

A holdout look needs a passing run at the exact fingerprint of all code and config. So everything
that changes code comes first, then a freeze.

| Step | Work | Protected (owner mode) |
|---|---|---|
| 1 | Sector data with dated overrides and coverage report; reach 95% coverage | No |
| 2 | Fixes 1 to 15; sectors into the backtest | Yes for most |
| 3 | Holdout rules, split checks, the T-bill series (still waiting on Aryan) | Yes |
| 4 | Practice stage: mode, separate folder, orders wired into the daily run; run it | Partly |
| 5 | Freeze code and config | - |
| 6 | Momentum validation on real data at the default capital (then Rs 10 lakh), once, logged | No |
| 6b | If 6 passes and stored sessions run from 2025-01-01 to at least 2026-12-31, open the holdout once. Pass: drawdown at most 21% and Sharpe above zero after costs, tax and the T-bill rate, run without ladder and kill, at the same capital. A fail ends this candidate | No |
| 7 | Gate paper at Rs 10 lakh, only if 6b passes | No |
| 8 | Before live: the live-size backtest and paper run above | No |

Also add `src/qp/decision/limits.py` and `stops.py` to the protected list.
