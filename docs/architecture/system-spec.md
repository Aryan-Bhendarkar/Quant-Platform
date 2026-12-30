# Quant Platform — System Spec (repo copy)

Source of truth for building. The human-readable version with diagrams is the Claude Doc
"Quant Platform — System Architecture, Features & Flow". If the two differ, this file wins for code;
raise the difference with the owner.

## 1. Vision and scope

A personal, autonomous quant system for Indian cash equities and ETFs. It researches, validates,
paper-trades and executes strategies inside risk limits it cannot change on its own. It is built
like a small quant firm: research desk, validation committee, portfolio manager, risk officer,
execution desk, operations — each a module.

| | Version 1 (2027) | Later (only after live results) |
|---|---|---|
| Market | NSE cash equities and ETFs, delivery | Defined-risk index options; US equities via Alpaca |
| Frequency | Daily bars, weekly/monthly rebalance | Intraday signals |
| Capital | Paper at ₹10 lakh, then a small live start (amount open, see the rules rewrite) → ₹1 lakh cap | Scale only on a 12-month live record |
| Not allowed | F&O, intraday, crypto, leverage, short selling | Reviewed one at a time |

Design principles: one code path (backtest = paper = live); validate before you believe; the risk
engine has the final word; probabilities, not votes; LLMs inform, never execute; everything logged
and reproducible; personal use and SEBI-compliant.

## 2. Architecture (top to bottom)

1. Market data (SmartAPI, NSE bhavcopy) and news/filings sources
2. Data layer (quality checks, point-in-time Parquet store) and Claude news job (`claude -p` → JSON)
3. Feature store (every row has `as_of`)
4. Research lab + validation harness → only passed strategies run; strategy plug-ins
5. Decision engine (calibrated probability per stock) → portfolio construction
6. **Risk engine — the final gate**
7. Live execution (OMS → OpenAlgo → Angel One) and paper engine (same orders)
8. Ledger, audit log, reconciliation

Control plane (reads every layer through FastAPI): web app, Telegram bot, Approvals inbox, MLflow,
monitoring. Its only write paths into trading are the kill switch and human approvals.

## 3. Modules

| # | Module | Package | Build or reuse |
|---|---|---|---|
| 1 | Data ingestion | `qp.data.ingest` | Build on SmartAPI + NSE files |
| 2 | Data quality & store | `qp.data.quality`, `qp.data.store` | Build (Parquet for market data; one DuckDB file for state) |
| 3 | Feature store | `qp.features` | Build |
| 4 | News & filings intelligence | `qp.llm` | Build on `claude -p` |
| 5 | Strategy library | `qp.strategies` | Build |
| 6 | Research lab | `research/` | Reuse vectorbt + Jupyter |
| 7 | Validation harness (PROTECTED) | `qp.validation` | Build |
| 8 | Decision engine | `qp.decision.meta` | Build (XGBoost, GPU) |
| 9 | Portfolio construction | `qp.decision.portfolio` | Build |
| 10 | Risk engine (PROTECTED) | `qp.risk` | Build |
| 11 | Execution / OMS | `qp.execution` | Reuse OpenAlgo as gateway; build OMS |
| 12 | Paper engine | `qp.execution.paper` | Build |
| 13 | Monitoring & alerts | `qp.monitor` | Build + Telegram |
| 14 | MLOps and scheduling | `pipelines/` | MLflow (file store); Windows Task Scheduler runs `qp run daily` |

## 4. Strategy interface and library

```python
class Strategy(Protocol):
    name: str
    role: set[Literal["sleeve", "signal", "gate"]]
    def generate(self, asof: datetime, universe: list[str], features: FeatureView) -> pl.DataFrame:
        """Columns: symbol, score (float), confidence (0..1). Must use only data with as_of <= asof."""
```

| Strategy | Role | Idea | Goes live |
|---|---|---|---|
| Index trend filter | sleeve + gate | Nifty 50 ETF above 200-day MA or positive 12-month return; else liquid ETF | Phase 3 (first) |
| Nifty 200 momentum, vol-scaled | sleeve | Top 20–30 by risk-adjusted 6/12-month return, skip last month, monthly | Phase 3 (second) |
| Quality + low volatility | sleeve | High ROE, low debt, low vol | Phase 3+ |
| Regime detector | gate | Index vs 200-day MA, realized-vol percentile; HMM later | With first sleeve |
| Results surprise drift | signal | Post-earnings drift | Phase 4, after 6 months logged |
| News/filings sentiment (Claude) | signal | Daily structured features | Phase 4, shadow first |
| Short-term reversal | signal | Last week's big losers bounce | Signal only |
| ML cross-sectional ranker | signal | XGBoost on all features | Phase 4 |

Research-only: pairs trading, option selling, order-block/SMC rules, any intraday idea.

## 5. Decision engine

Signals are inputs to one meta-model (XGBoost, purged CV), never votes. Output is calibrated
(isotonic; reliability curve + Brier score checked weekly). Trade only if
`p × expected_gain − (1 − p) × expected_loss > round_trip_cost`. Size by probability: half Kelly ×
volatility target, capped at 10% per stock. Then the risk gate. Every decision stores
`reason_json` (features, signals, p, sizing steps) for the UI's Explain button.

## 6. Risk engine

Deterministic, 100% test coverage, limits in `config/risk_limits.yaml` (24-hour change delay).
Pre-trade checks: instrument allowed; ≤10% per stock; ≥15 holdings in momentum sleeve; ≤30% per
sector; 15% annual vol target; limit orders within ±2% of the last close; ≤2 orders/s; ≤25% daily turnover;
no leverage, shorts or averaging down; decision data must be the last completed session's close.
Disaster stop per position: 3 × ATR(20), clamped to 12–25%, held at the broker as a GTT in live
and simulated identically in backtest and paper (ADR 0007). No-trade band and tax-aware holds in
rebalancing.
Drawdown ladder from peak: −10% alert, −15% halve exposure, −20% kill switch.
Kill switch triggers: ladder, reconciliation mismatch, repeated order errors, stale data, manual
(UI button, Telegram `/kill`). It cancels orders, stops strategies, moves to the safe ETF, alerts.
Restart needs a human, a post-mortem and a fresh paper pass.

## 7. Autonomy

System alone: data, features, news job, signals, weights, orders through the risk gate,
reconciliation, cutting risk, kill switch, retraining in shadow, writing proposals.
Human: promoting to live, changing risk limits or instruments (Git + 24 h), restart after kill
switch, adding capital.

## 8. Daily flow (laptop-only, ADR 0006)

One job, `qp run daily`, started by Windows Task Scheduler at 19:30 on weekdays, at log-on and at
07:30, with catch-up for missed starts. It processes every pending trading day in order, then exits:

1. Health check (disk space, data folder, last run status) and lock
2. End-of-day data for each pending session (bhavcopy, corporate actions) + quality checks
3. Feature store update
4. News and filings job (Claude, one batch) for the pending period
5. Signals → meta-model (when live) → target weights → risk gate
6. Orders for the next session's open: paper fills at the next open + slippage; live (Phase 3)
   as after-market orders (AMO) placed that evening, plus a daily re-sync of broker-side GTT
   disaster stops, so nothing depends on the laptop being on during market hours
7. Reconciliation of the ledger (paper or broker)
8. Report: Telegram summary, Markdown report in `docs/journal/`, healthchecks.io success ping
9. Sundays: weekly backup and the research loop (when enabled)

Nothing runs between jobs. The laptop only needs to be on for a few minutes once between 16:30
and 08:30. A missed day delays a rebalance by one day; the next run catches up.

## 9. Strategy lifecycle

Idea → Research → **Validation gate** → **Paper gate** → **Live gate (small start, amount open)** → Live (max ₹1 lakh)
→ Retired → Post-mortem → Idea. Any failed gate returns to Research. ML models add shadow mode
(3 months beside the live model) before promotion.

## 10. LLM layer

Jobs: news & filings analyst (daily `claude -p` batch, fixed prompt + JSON schema, stored with
receive time), research co-pilot (interactive Claude Code + Kite MCP read-only), trade explainer
(from logged facts), post-mortem drafter. Rules: point-in-time only; versioned prompts (a prompt
change is a new feature version); one batch a day on the Pro plan; if the job fails the decision
engine runs without news features. Local fallback: FinBERT on the GPU.

## 11. UI (13 screens)

Persistent: mode banner (PAPER blue / LIVE amber), today's P&L and drawdown, health dot, Kill
switch. Screens: Command Center, Portfolio, Market Research, Strategy Lab, Backtest Studio, Tear
Sheet, Signals & Decisions, Risk Console, Orders & Execution, Drift Monitor, Approvals Inbox,
Journal & Reports, Settings & Health. Principles: mode never ambiguous; every number explains
itself; reducing risk is one click, adding risk goes through approvals; glanceable first;
phone via Telegram.

## 12. Data model

Parquet: `prices_daily`, `universe_membership`, `corporate_actions`, `features`.
DuckDB state file (`$QP_DATA_DIR/state.duckdb`, single writer = `qp run daily`): `news_features`, `signals`, `decisions`, `orders` (idempotent id, mode, algo_tag),
`fills_ledger` (charges breakdown), `audit_log` (append-only). MLflow runs link by `run_id`.

## 13. Self-evolving loop

Level 1 models: weekly walk-forward retrain in shadow, auto-rollback. Level 2 strategies: research
agent (`claude -p`, Sundays, ≤5 hypotheses) builds candidates on a research branch, validates
through `qp validate`, passes go to the locked holdout once, then a proposal for the owner. Level 3
code: PRs through CI and reviewer agents. Controls: trial ledger in the deflated Sharpe, locked
holdout (from 2025-01-01), protected zone enforced by hooks.

## 14. Deployment

**Now (phases 0–2): the owner's laptop only, native Windows (ADRs 0006, 0008).** uv + Python 3.12,
no WSL2, no Docker, no services. Repo at `A:\Quant Platform`, data and state in `A:\qp-data`.
One scheduled job at below-normal priority, 4 threads, about 2 GB peak. Dashboard, MLflow UI and
notebooks start on demand. Missed runs alert through healthchecks.io; summaries go to Telegram.
Defender exclusions on the repo, data folder and uv cache.

**Live orders without a server (Phase 3 default):** the laptop keeps running everything; only
broker API traffic leaves through a small static-IP VPS used as a private exit node. Confirm with
the broker first.

**Later, if needed: a server.** Either the home i3 laptop (after an 8 GB
RAM + SSD upgrade, Ubuntu Server, Tailscale) or a small Mumbai VM. Live orders need a whitelisted
static IP, so the execution gateway (OpenAlgo) runs there. Only scheduling and the state store
change; strategy code does not.

## 15. Gates

Backtest: ≥12 years incl. 2008, 2020, 2022; costs 0.3%/side + tax; walk-forward Sharpe ≥ 0.6;
DSR ≥ 0.95 with all trials; Sharpe > 0.4 at ±20% params; max DD ≤ 35%; beats Nifty 50 TRI on
risk-adjusted return or max drawdown.
Paper: ≥6 months and ≥6 rebalances; within ~2 pts/yr of a backtest re-run; 0 unreconciled in 30
days; kill switch tested; no manual overrides.
Live: 3 months with fills and costs matching paper, then up to ₹1 lakh.

## 16. Benchmarks and paper

Targets after costs and tax: similar return to Nifty 50 TRI with a smaller max drawdown; within a
few points of Nifty 200 Momentum 30 TRI; Sharpe 0.8–1.0 over a cycle (>1.5 on daily equities is a
red flag). Paper angles: (1) agentic alpha discovery under multiple-testing control; (2)
forward-collected LLM news features in Indian equities.

## 17. Output first (ADR 0007)

Goal: net returns after costs and tax with small drawdowns. Levers in order: honest validation,
risk sizing (vol target, caps, ladder, disaster stops), costs (no-trade band, monthly rebalance),
tax (hold borderline positions near 12 months for LTCG), execution (next-open limit orders,
implementation shortfall tracked), then signal improvements. Speed targets: daily run < 2 min,
dashboard screens < 1 s, features computed once, vectorized backtests.

## 18. Operating modes (ADR 0009)

A mode agent (tray icon, `qp mode`, Telegram `/eco`, `/normal`) starts at log-on:

- **Away:** laptop off/asleep or market closed. Broker holds AMO orders and GTT disaster stops.
- **Present:** laptop on during 09:15–15:30 IST and not Eco. Websocket quotes for held and pending
  stocks, risk and news watch every minute, alerts; may reduce or cancel, never add.
- **Eco:** owner switch. Watcher stops, research jobs suspend, the daily run defers until Eco ends
  or its 08:30 deadline.

Pre-open check (~08:30, before the 09:00 pre-open auction; wake timer only on AC power): overnight
news for stocks with pending orders can cancel or shrink them, never add. Paper trading logs which
days were Present so simulated results include only the protection that actually ran.
