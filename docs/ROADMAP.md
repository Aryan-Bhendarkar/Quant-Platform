# ROADMAP: from today to a proven paper-trading record on NSE (v1)

Goal of v1: a system that trades **on paper only**, every NSE trading day, with a record honest
enough that a quant firm would read it: costs and tax on, no look-ahead, no survivorship bias, every
trial counted, and an out-of-sample window opened once. **No real money, no broker account, no live
order API, no paid service in v1** (hard limit). Phases P3 (live) and P4 (ML) of the ticket index
are out of scope here.

Honesty rule for results: a high Sharpe is a red flag, not a win. Target after costs and tax is
roughly Nifty 50 TRI return with a smaller max drawdown, Sharpe 0.8 to 1.0 over a cycle (system-spec
§16). Any result above 1.5 is treated as a bug until proven otherwise.

Each milestone has a **done-check**: a command or an artifact, not an opinion. A milestone is done
only when the independent verifier (docs/TEAM.md) has said so in writing. Protected-zone tickets
are marked (P) and need owner mode (docs/OWNER-MODE.md).

## M0: Trustworthy data (in progress)

Tickets: P0-10, P0-11, P0-13 close-outs, P0-15, P0-05, P0-06, P0-18, P0-19, P0-24 (new, see below).
- Adjusted prices for splits, bonuses and dividends; point-in-time liquid universe (top 200 by
  6-month median traded value, rebuilt monthly); every dataset stamped `coverage = full | survivor_only`.
- Nightly run stops failing on harmless "incomplete" checks.

**Done-check:** `uv run pytest -q` green; a test that adjusts a known split (e.g. a published bonus)
and matches NSE's adjustment factor; `qp` reports universe overlap with official Nifty 200 per year
2015 to 2026 and refuses a `survivor_only` backtest with a clear message; seven nightly runs in a
row end `status=0` with no manual rescue.

## M1: Feature store with leakage tests

Ticket P1-01 (plus P0-08 as the benchmark reproduction).
- Every feature row carries `as_of`; features computed once and cached.
- Leakage tests: shuffling the future must not change any feature at time t; each feature is
  re-computed with data truncated at t and must match.

**Done-check:** `uv run pytest -q -m leakage` green and includes a deliberately leaky feature that
the test catches; Nifty 200 Momentum 30 reproduction tracks NSE's published index within a stated
tolerance (the tolerance is written down before the run).

## M2: Strategy interface and honest backtester (P)

Tickets P1-02 strategy interface and index trend filter, **P1-03** harness (P), **P1-04** trial
ledger, MLflow, deflated Sharpe, CPCV (P), **P1-05** locked holdout (P), plus the P0-20 cost
reconciliation (P) and P0-23 tax code (P).
- Walk-forward with close-to-next-open fills, real costs (statutory charges + slippage) and tax on
  every fill; ±20% parameter perturbation; Nifty 50 TRI benchmark; HTML + JSON tear sheet with every
  gate marked pass or fail; assumed cost lines listed with their share of total cost.
- Every run is a ledger row; the deflated Sharpe uses the trial count; the 2025-01-01 holdout opens
  once per candidate.
- Tax includes cess and loss netting; the 2018 grandfathering close is supplied by the harness.

**Done-check:** a "do-nothing" strategy and a "random picks" strategy both run end to end and
fail the gates (a harness that cannot fail a bad strategy is broken); a test proves every fill
carries non-zero statutory charges and the cost total exceeds statutory + slippage; the verifier's
checklist (lookahead, costs, ledger, holdout) is signed; a hand-calculated 3-trade example matches
the engine to the paisa.

## M3: First strategies and honest verdicts

Tickets P1-06 (Nifty 200 momentum, volatility-scaled) and the index trend filter as a sleeve and gate.
Then at most 3 to 5 further hypotheses (quality plus low volatility, short-term reversal as a
signal), each written down with its economic reason before the test.
- Verdicts are reported as they come. A failing strategy is a result, not a problem.

**Done-check:** each candidate has a hypothesis file, a tear sheet, a ledger row and a verdict
(pass or fail) in `docs/research/`; the ledger trial count is quoted next to every Sharpe.

## M4: Ensemble with voting and confidence

Aryan asked for voting and confidence. ADR 0004 chose a **meta-model, not plain voting**, because
a majority vote ignores how strong and how correlated the signals are. The roadmap keeps both ideas:
- v1a: a transparent, rule-based **confidence-weighted vote** over validated strategies (each
  strategy outputs score and confidence; weights come from walk-forward results only, never in-sample).
- v1b: the ADR 0004 meta-model (calibrated probability, purged CV) only after the vote works and
  shows it adds value out of sample. Needs a short ADR amendment (lead drafts it, Aryan is told).
- Only strategies that passed M2's gates may vote. The ensemble itself goes through the same gates
  and counts as new trials.

**Done-check:** ensemble tear sheet beats its best single member on drawdown or risk-adjusted return
net of costs, out of sample, or the milestone reports honestly that it does not and the simpler
strategy stays; calibration plot and Brier score recorded (v1b).

## M5: Portfolio construction and risk management (P for risk)

Tickets P1-07, P1-11, **P1-08** (P).
- Position sizing (cap 10% per stock, at least 15 holdings in the momentum sleeve, 30% per sector),
  no-trade band, tax-aware holds, disaster stops (3 x ATR(20), clamped 12 to 25%), drawdown ladder
  (-10% alert, -15% halve, -20% kill switch), pre-trade checks, kill switch with every trigger wired.
- Same rules run in backtest and paper.

**Done-check:** risk engine tests at 100% coverage; for each pre-trade rule a test that tries to
break it and is refused; a replay of 2008 and 2020 shows the ladder firing; risk reviewer signs.

## M6: Paper-trading loop

Tickets P1-09 OMS and paper adapter, P1-10 `qp` CLI, then P2-01 state schema, P2-02 paper engine as
steps of `qp run daily`.
- Each evening: decide on the last completed close, record orders for the next open, next morning's
  fills at the actual open plus slippage, costs and tax booked, ledger reconciled.
- Orders are idempotent; a retry cannot double-send; the paper adapter receives the same order
  object a live adapter would.

**Done-check:** 10 consecutive trading days run unattended with zero unreconciled days; a deliberate
double-send test creates one order; killing the process mid-run and restarting leaves consistent state.

## M7: Phone alerts and monitoring

Tickets P2-05 (Telegram **bot, free** only), P2-06 drift monitor, P2-07 missed-run alert and weekly
backup.
- Daily summary and alerts to the phone; alerts on: failed run, stale data, drawdown ladder step,
  kill switch, reconciliation mismatch, cost drift, paper vs backtest drift.
- A free healthchecks.io tier or a Telegram message for missed runs (no paid service).

**Done-check:** each alert type is fired once on purpose in a test and received on Aryan's phone
(he confirms; unverified until he does); a missed run alerts within 26 hours.

## M8: Claude research layer (analysis only)

Tickets P0-17 follow-ups, P2-08 weekly research loop, P4-03 evaluation of forward-collected news features
(shadow only).
- Claude reads filings and news and writes structured features and text. It never places orders and
  `qp.llm` may not import `qp.execution` (CLAUDE.md rule 8).
- The weekly research agent proposes at most 5 hypotheses a week, each logged; nothing is promoted
  without the gates.

**Done-check:** an import-graph test that `qp.llm` cannot reach `qp.execution`; news features are
logged with `as_of` and evaluated in shadow mode for at least a quarter before they may influence
any decision (they may never affect paper decisions in v1).

## M9: Dashboard (read-only)

Tickets P2-03, P2-04 (the four first screens: Command Center, Signals and Decisions, Risk Console,
Tear Sheet).

**Done-check:** each screen loads in under 1 second from `state.duckdb` opened read-only.

## M10: Proven paper record

Paper gate from `config/validation.yaml`: at least 6 months and 6 rebalances, paper within about 2
points a year of a backtest re-run on the same dates, 0 unreconciled days in the last 30, kill switch
tested, 0 manual overrides. The 2025-01-01 holdout is opened once for the final candidate.

**Done-check:** a published (private repo) paper report: net-of-cost-and-tax equity curve against
Nifty 50 TRI, max drawdown, the number of trials behind the chosen strategy, every assumed cost
line, and the holdout result opened once. The verifier signs the report. Anything the data cannot
support is marked unverified in the report.

## M11: Research paper (see docs/END-GOAL.md)

Starts after the momentum verdict (rules rewrite step 6, or 6b if reached), pass or fail, and only
while it takes no time from the later steps. Code stays outside `src/qp` and `config`; a change that
must go there is (P). Needs Aryan's approval for a separate paper ledger (CLAUDE.md rule 4) first.
- R-1: survivor-only research runner, and the agent run on both data sets.
- R-2: planted-edge harness and the gate's detection rate.

**Done-check:** a test proves the live path cannot enable either mode; the platform's trial count
and code fingerprint are unchanged by paper-only work; an arXiv draft reports every result with its trial
count.

## Standing work (any milestone)

- Keep `docs/STATUS.md`, `docs/HANDOFF.md` and the ticket index current at the end of every run.
- P0-24 (new): nightly run treats "NSE MCP incomplete" on a non-evening run as pending, not failure.
- Re-check the cost and tax tables whenever the rules change (Finance Act 2026 not yet read).

## Order and dependencies

M0 -> M1 -> M2 (needs owner mode) -> M3 -> M5 (risk, needs owner mode) -> M6 -> M7 in parallel with
M4 and M8 -> M9 -> M10. Before owner mode is granted, the team works M0 and M1 and the unprotected
parts of M3 to M6 (strategy code, portfolio construction, CLI, alerts), and writes proposals for the
protected parts.
