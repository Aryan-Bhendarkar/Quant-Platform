# Self-improving platform: plan (2026-12-30)

Builds on `rules-rewrite-2026-12-29.md` (paper first). No protected file is changed by this plan. Reviewed once by an Opus agent; its findings are worked
in, and the revised text has not been re-reviewed.

## Aim

A paper-trading system that records what it does, finds its mistakes, researches fixes and takes
them on only when they are shown to be better. Target: the best net return after costs and tax we
can honestly show. No return is promised, and no edge has been shown yet.

## Three ways to build it

| | How it improves | Trade-off | Verdict |
|---|---|---|---|
| A. Self-editing agent | Each night an agent changes the running strategy from yesterday's results | Fast and looks alive, but it fits noise, and no result can be trusted or published | Reject |
| B. Champion and challengers | The running version is frozen; changes run beside it and replace it only by a written rule | Slower; every claim is checkable | **Chosen** |
| C. Online-learning model | A model retrains continuously and trades | Needs much more data than daily bars give | Later, as a challenger inside B |

## The loop

| Step | When | Who does it | Output |
|---|---|---|---|
| 1. Run | Each session | Code only | Orders, fills (paper) |
| 2. Journal | Each session | Code only | Every decision: inputs, version, reason, order, fill, refusal |
| 3. Post-mortem | Nightly | Code computes; Sonnet explains | Mistakes, each tagged with a class (below) |
| 4. Backlog | Nightly | Haiku sorts and removes repeats | One ranked list |
| 5. Research | Weekly | Sonnet (research-agent) | A written hypothesis with a kill rule, then a challenger |
| 6. Test | On demand | Code (`qp validate`) | Ledger row, tear sheet |
| 7. Shadow | Every session | Code only | Challenger's decisions and simulated fills beside the champion's |
| 8. Promote or reject | When a shadow period ends | **Code applies the rule**; Opus reviews; Aryan approves | New champion or a recorded failure |
| 9. Watch and roll back | Each session | Code only | Return to the previous version if the new one breaks a written limit |

No model places an order (CLAUDE.md rule 8) or decides a promotion. Opus only reviews and supervises.
Jobs run as `claude -p` from Task Scheduler on the existing subscription, one heavy job at a time.

## What a "mistake" is

Most bad days are not mistakes. The post-mortem must not treat a loss as one.

| Class | Example | How it is fixed | Bar to accept |
|---|---|---|---|
| Defect | Order refused wrongly, missed session, bad data | Ticket, test, fix | Failing test then passing; review; CI |
| Execution | Fills worse than assumed | Challenger order rule | Shadow comparison over enough fills |
| Signal | A new or changed way of choosing stocks | Hypothesis, `qp validate`, shadow | All of the next section |
| Risk rule | A limit that looks wrong | Proposal to Aryan | His decision only; the loop never loosens risk |

## Before the loop can work at all

Four gaps in today's code, each needing an owner-mode session:

1. **A new strategy cannot be tested.** `qp validate` accepts only names listed in protected
   `validation/backtest.py`, with parameters in `config/`. Add a candidate registry outside the
   protected zone, with the protected harness still enforcing universe, costs and logging.
2. **A fitted model cannot pass.** The harness fails it on purpose until CPCV is wired in.
3. **The research agent is not fenced.** The weekly script lets it run `pytest`, and under pytest the
   holdout settings can be redirected; reading price files directly is not blocked either. Run
   research under a separate Windows account that sees only a data copy ending 2024-12-31.
4. **Its instructions feed it paper results.** `weekly-research.md` asks the same run to report live
   and paper performance and to read recent journals. Split reporting from research, and give
   research a fixed list of allowed fields.

**If momentum fails, there is no champion.** Fallback: a simple rule-based book labelled
"unvalidated, never live", to exercise the loop. It runs on live days only after the holdout has
been opened or formally given up.

## Promotion rule for signal changes (the honesty guard)

All must hold:
1. Written before testing: economic reason, expected effect, what result kills it.
2. Logged in the trial ledger, pass or fail, including model training runs.
3. Passes every walk-forward gate, **and beats the champion** on the same walk-forward days, after
   costs and tax, by a margin set in advance that accounts for the number of trials.
4. Runs in shadow as a **harm check** (proposed: 6 months and 6 rebalances): not worse than the
   champion, or than the original frozen version, by more than a margin set in advance. Also check
   turnover, cost, exposure and tracking against a backtest rerun, which show faults sooner.
5. The paper-gate record restarts only if decisions change. Shadow days of the unchanged version,
   on the same order path, count towards it.

Without this, one signal change takes about a year. So several challengers run side by side, and
defect and execution fixes are the fast loop. A fix counts as decision-changing unless replaying
past decisions gives identical results.

**Trial budget.** The ledger counts backtests, not ideas: one momentum validation is 13 (26 if the
brokerage stress rerun runs). The observed Sharpe needed for deflated Sharpe 0.95 is roughly:

| Ledger trials | Sharpe needed |
|---|---|
| 54 (now) | 0.88 |
| 80 | 0.92 |
| about 680 (a year at 2 ideas a month) | 1.07 |
| about 6,800 (a year at 5 ideas a week) | 1.21 |

(Reviewer's approximation: 20 years, normal returns, variance at its floor.) The spec's own target
is 0.8 to 1.0. So decide **before the momentum run** how perturbation and near-identical runs
count, and set the budget in ledger trials. Proposed until then: at most 2 ideas a month.

## Where the idea would break, in plain words

1. **"Tune it during paper trading for better performance."** Six months cannot tell a good change
   from a lucky one. One standard error on a yearly Sharpe from 6 months is about 1.4 (the 95% range
   is about ±2.8). Two versions whose returns correlate at 0.90, compared side by side, differ by
   chance by about 0.63 (one standard error) over 6 months and 0.45 over a year. With a margin of
   0.3, a challenger truly worse by 0.5 would still pass roughly 38% of the time, and an equal one
   fail roughly 32% (reviewer's illustration). So shadow catches only large harm. Nightly tuning on
   paper profit would be fitting noise.
2. **"Paper money, so go for maximum performance."** Paper is where we can try many things, not where
   we should take more risk: results under looser limits say nothing about the real account. Be bold
   in the number of ideas written down and in shadow books, not in limits.
3. **Walk-forward history gets used up.** After many trials on 2005-2024, passing it means less.
   Forward shadow results are the only fresh evidence.
4. **The locked holdout leaks through the loop.** Paper days are 2025-and-later prices. If the
   research agent reads how stocks and strategies did on them and then designs a change, the holdout
   is no longer unseen for that change. Stop hits and drawdown alerts leak returns too. A model
   trained after January 2025 may also know part of the period. Proposed: **every LLM-proposed signal
   is marked "holdout not usable"** and judged forward only.
5. **The models already know the past.** A Claude model has read about market history up to its
   training cutoff. Its ideas tested on that period, and any LLM-made signal, look better than they
   are. LLM signals are judged only on days after they are registered.
6. **Opening the holdout needs a passing run at the exact current code** (all of `src/qp` and
   `config/`). So build first, then freeze, validate and open it, before any paper day that would
   fall inside it. It is used once, for the first momentum version. Loop code that does not affect
   decisions should live outside `src/qp`.

## ML and training

- First model: the meta-model of ADR 0004 (score how likely a momentum pick is to work), as a
  challenger. It starts only after momentum has a logged verdict and CPCV works. This adds ML to
  the v1 roadmap, which left it out.
- Train on the laptop's GPU first (ADR 0010), as one heavy job. Move to Kaggle only if a measured
  run does not fit, with an ADR. Kaggle would get derived features dated before 2025 only, as a
  private dataset; that sends market data to an outside service, so the source terms are checked and
  nothing is uploaded without Aryan's yes.
- Fixed seeds, purged time splits, model file and metrics hashed.

## Trader personas

Researched by an Opus agent from public sources on 2026-12-30; several were read only as abstracts
or summaries. A persona is a written rule inspired by a method. **It will not reproduce the
trader's returns**, and every record below is filtered by survivorship.

| Persona | Rule (top 200, long only) | Record and how well verified | Turnover a year |
|---|---|---|---|
| Conservative (van Vliet, Robeco) | Quarterly: 100 lowest 36-month volatility, then top 20 by 12-1 momentum | Manager-reported funds, gross of fees; modest margin over the index with smaller falls | 150-250% |
| Trend rider (Wilcox) | Weekly: buy at an all-time closing high, sell below high minus 10 x ATR(42); 20 slots | A research study, not fund returns | about 120% |
| Trend template (Minervini) | Monthly: price above 50 > 150 > 200-day averages, near the 52-week high, top 20 | Contest wins, not an audited long record; a published coding did badly on Indian stocks | 200-400% |

- **Test in that order**, against plain momentum as the control. Low volatility plus momentum has
  the best Indian support.
- **Not tested separately:** Asness (that is plain momentum), Driehaus (6-month momentum with more
  trading, and needs earnings), Turtle (a faster, costlier trend rider).
- **Excluded:** Simons (secret), Darvas (record disputed), O'Neil (needs earnings data), Soros,
  Druckenmiller, Tudor Jones, Livermore (discretionary or leveraged), Buffett, Lynch,
  Jhunjhunwala (need fundamentals and judgement).
- **Not transferable:** leverage, shorting, futures, chart judgement, earnings data we do not hold.
  The history starts in 2005, so "all-time high" means since then.
- **Cost:** each validation is at least 13 ledger trials, and three tests need a much stronger
  result each to mean anything. They need the candidate registry (gap 1) and go through `qp
  validate` like everything else.

Sources: [Conservative Formula](https://en.wikipedia.org/wiki/Conservative_Formula_Investing),
[Robeco](https://www.robeco.com/en-ch/insights/2025/05/8-out-of-9-conservative-equities-scores),
[Wilcox and Crittenden 2005](https://www.cis.upenn.edu/~mkearns/finread/trend.pdf),
[2025 follow-up](https://concretumgroup.com/does-trend-following-still-work-on-stocks/),
[contest release](https://prnewswire.com/news-releases/stock-trader-wins-us-investing-championship-a-second-time--breaks-record-301466652.html),
[Minervini coding](https://www.marketinout.com/blog/minervini-trend-template-backtest-markets).

## Morning advisor

One extra Claude call a day inside the existing news job, counted within the 80-call cap. It speaks
on the first run of a weekday that starts before noon (the 07:30 task, or a morning log-on).

- **Input:** the date and the list of liquid symbols. Nothing about holdings leaves the machine.
- **Output:** picks (buy, avoid or watch; symbol, horizon in sessions, confidence, reason, source
  links) and what to research next. Stored in the state database and written as a file the
  dashboard can show later.
- **Scoring:** entry is the open of the first session *after* the day the pick was made; exit is the
  close after the horizon. Each pick is compared with the median of the same list over the same
  days, after costs. The scoring function is written; feeding it live prices needs an owner-mode
  line (`docs/proposals/2026-12-30-advisor-scoring.md`). Picks are logged meanwhile.
- **Showing it:** `reports/advisor/latest.md` is readable today; the JSON beside it is for the
  dashboard (ticket P2). No dashboard exists yet.
- **It places no orders and feeds no strategy.** To earn a role it needs a long forward record, set
  in advance (proposed: 12 months and 200 scored buy picks), and then it enters as a challenger.
- **It cannot be backtested**, because the model already knows the past. Its scores are also 2025+
  performance facts, so they are not given to the research agent.



## Tools other traders use (shortlist, nothing installed)

Researched from public pages; none tested. No reliable data on what quant teams actually use.

| Option | What it is | Can it trade? | Verdict |
|---|---|---|---|
| NSE's official MCP | Free end-of-day data and delayed quotes | No | The one worth adding, after Aryan accepts its terms. We already use it to verify closes. Unadjusted prices, no news |
| Anthropic's financial-services skills (`morning-note`, `thesis-tracker`) | Prompt templates, free | No | Borrow the text later if the advisor's notes are weak |
| Zerodha, Upstox, Tickertape, Dhan, Groww MCPs | Broker account access | Most can | Reject: account access and interactive login, nothing paper trading needs |
| Daloopa (on the account, not signed in) | Company fundamentals | No | India coverage not confirmed either way; check before relying on it |
| Community NSE, screener and yfinance servers | Unofficial data | No | Reject: unaudited, some scrape |

Aryan decides each install.

## Turning it into a paper

Not new on its own: agent loops for strategies, with trial ledgers, deflated Sharpe and locked
holdouts, already appear in 2026 preprints and open-source tools. I saw only abstracts and search
summaries, so read these before citing: the survey "Agentic Trading" (arXiv 2605.19337), AllPath
(arXiv 2610.26662), EVOQUANT (arXiv 2607.12455), Look-Ahead-Bench (arXiv 2601.13770).

A possible contribution: **how well do an agent's proposed improvements survive forward?** The unit
of study is the proposal, not the portfolio: every change the loop proposes, including rejected
ones, pre-registered, with its backtest gain and its forward result after costs and Indian taxes.
Add detection and false-alarm rates on defects planted on purpose. A frozen copy of the starting
system runs beside the improving one as a secondary result, and both get the same defect fixes, so
the gap measures research and not bug fixing.

One portfolio pair cannot settle returns: detecting a 0.2 Sharpe gain at 0.90 correlation would take
about 31 years. "It did not help" is a publishable answer if the test was fair.

**Record from day one:** version of code, config, prompts and model for every decision; every
proposal and its fate; the frozen copy's decisions.

## Build order

| Step | Work | Needs owner mode |
|---|---|---|
| 1 | Sector data with dated overrides and coverage report | No |
| 2 | Rules fixes 1-13 (rewrite), sectors into the backtest | Yes, mostly |
| 3 | Holdout rules; research fence; candidate registry; how trials are counted | Yes |
| 4 | Practice stage; wire orders into the daily run | Partly |
| 5 | Decision journal, post-mortem, backlog | No |
| 6 | Shadow books, frozen copy, promotion rule | Partly |
| 7 | Freeze; momentum validation once; open the holdout if it passes | No |
| 8 | Gate paper (or the unvalidated fallback book) | No |
| 9 | CPCV, then the meta-model as first ML challenger | Yes, partly |

**Measured on 2026-12-30, with a stand-in.** Using the industry field of the announcement files we
hold (878 companies, not the constituent list), only 61% to 73% of each year's liquid universe for
2005-2024 gets a label. So labels from a current list are not enough for the backtest: the gaps need
filling from a second dated source, or the backtest needs a written rule for unlabelled names.

**A limit of step 1.** The labels are today's, applied to past years, and companies that have since
left the list have none. Unlabelled names are capped together, so a backtest could quietly hold less
of companies that later disappeared. Coverage by year must be reported, and this settled, before the
labels go into the backtest.

## Decisions only Aryan can make

1. Who promotes. Proposed: tested defect fixes merge as now; a new strategy version needs your yes.
2. Trial budget: 2 signal trials a month instead of 5 a week.
3. That LLM-proposed signals never get to use the locked holdout.
4. Kaggle: only if the laptop proves too small, whether features may be uploaded.
5. Owner-mode sessions for steps 2, 3 and 9, and a second Windows account for research.
6. Whether to run the unvalidated fallback book if momentum fails.
