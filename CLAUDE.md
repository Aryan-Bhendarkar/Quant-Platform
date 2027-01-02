# CLAUDE.md — Quant Platform

You are building a personal, autonomous quant trading platform for Indian cash equities and ETFs
(NSE, delivery only, daily bars). Owner: Aryan (GitHub: Aryan-Bhendarkar). Personal use only.

Read `docs/architecture/system-spec.md` before your first task in a session. Work comes from
`docs/tickets/` — one ticket at a time, in order, unless the owner says otherwise.

## Non-negotiable rules (money depends on these)

1. **No look-ahead.** Any value used at time t must have been knowable at time t. Every feature row
   carries `as_of`. Decisions use the official close of the last completed session (known after
   16:30 IST) and trade at the next session's open; backtests, paper and live all use this
   close-to-next-open convention (ADR 0006). When unsure, lag by one day.
2. **No survivorship bias.** Universes come from point-in-time index membership
   (`universe_membership` table), never from today's constituents.
3. **Costs and tax are always on.** Every backtest uses `qp.validation.costs` (STT, stamp duty,
   exchange fees, SEBI fee, GST, brokerage, slippage) and reports after-tax returns. A backtest
   without costs is a bug.
4. **Every experiment is logged.** Each backtest or model fit is an MLflow run and a row in
   `docs/research/trial_ledger.csv`. Never delete or edit past ledger rows. The deflated Sharpe ratio
   uses the ledger's trial count.
5. **The locked holdout stays locked.** Data from `holdout.start` in `config/validation.yaml`
   onward is never loaded during research. Only `qp.validation.holdout.open_once()` reads it, and it
   records the opening in the ledger.
6. **The protected zone is read-only for you.** Never edit: `src/qp/risk/`, `src/qp/validation/`,
   `src/qp/decision/limits.py`, `src/qp/decision/stops.py`, `config/`, `docs/research/trial_ledger.csv`, `.claude/hooks/`, `.claude/settings.json`, any
   `.env` file. A hook blocks these edits. If a change there is needed, write a proposal in
   `docs/proposals/` and stop. Do not try to get around the hook.
   Exception: a ticket marked `protected: owner-mode` builds a protected module. Work on it only
   when the environment variable `QP_OWNER_MODE` is `1` (`$env:QP_OWNER_MODE` in PowerShell,
   `echo $QP_OWNER_MODE` in Bash): the owner started the session that way and reviews every line. Otherwise stop and tell the owner the ticket needs owner mode.
7. **No broker secrets in code, logs, prompts or commits.** Secrets come from environment variables
   loaded from `.env` (git-ignored). Never print them. Never read `.env` files.
8. **LLMs never place orders.** Code in `src/qp/llm/` may only produce features and text. It must
   not import from `src/qp/execution/`.
9. **Allowed instruments only:** NSE cash equity and approved ETFs. No F&O, intraday, short
   selling, leverage or crypto code paths, even "for later".
10. **Same code path everywhere.** Strategy code must not know whether it runs in backtest, paper or
    live. Only the broker adapter differs. Rules that exist live (disaster stops, no-trade band,
    tax-aware holds, next-open fills) must also run in backtest and paper (ADR 0007).

## What matters most: output (ADR 0007)

Net returns after costs and tax, with small drawdowns, are the goal; everything else serves it.
When choosing between two designs, prefer the one that (in order) avoids fooling us (leakage,
overfitting), cuts drawdowns, cuts costs and tax, then improves returns. Measure every change on
the tear sheet before and after. Speed matters where it helps research throughput and a responsive
app: features computed once, vectorized backtests, daily run under 2 minutes, dashboard screens
under 1 second.

## How to work

- **One ticket per branch:** `git switch -c ticket/P0-03-cost-model`. Small commits. Open a PR when
  the ticket's acceptance criteria pass.
- **Test first** for anything in `costs`, `risk`, `validation`, `execution` and `data/quality`:
  write the failing test, then the code. Use Hypothesis for property tests on money math.
- **Before you say a ticket is done:** `scripts\windows\check.ps1` passes (ruff, mypy --strict, pytest), every
  acceptance criterion is ticked in the ticket file, and you ran the code on real data where the
  ticket says so. Paste the command output in the PR body.
- **Ask the quant-reviewer agent** to review any change touching features, labels, backtests or
  the decision engine before opening the PR.
- **Decisions:** a choice that changes architecture, a dependency or a data source gets an ADR in
  `docs/adr/` (copy `docs/adr/TEMPLATE.md`).
- **Git identity:** use the identity already configured on the machine (`git config user.name`,
  `user.email`). Never invent or change an author name or email. If none is set, stop and ask.
- **Don't guess APIs.** For SmartAPI, OpenAlgo, vectorbt, Polars, DuckDB, MLflow and FastAPI, check
  the installed version's docs or source before writing calls.
- **NSE websites: polite automation only (ADR 0017).** Automated requests to nseindia.com and
  niftyindices.com are allowed at **at most 4 a minute, one at a time, 60 per run**, and only
  through `qp.data.nse_web.nse_transport()` — never direct `urllib`, `httpx` or a browser tool.
  Cache every file; never re-fetch one we hold. One honest `User-Agent`: no browser
  impersonation, no rotating agents, proxies or IPs. **A 403, 429 or captcha is a stop** — report
  it, never retry around it. Bulk backfills (hundreds of files, e.g. historical bhavcopy) stay
  owner downloads, and price history comes from the ADR 0014 third-party route. A ban would take
  out the owner's home IP, so when in doubt, fetch less.

## Stack (see ADRs 0001, 0010)

Python 3.12, uv, Polars, DuckDB (market data via Parquet, state in one DuckDB file), vectorbt, Numba,
XGBoost on the GPU for model training (with a CPU fallback), scikit-learn, MLflow (file store), FastAPI, Pydantic v2, pytest + Hypothesis. UI: Next.js,
TypeScript, Tailwind, shadcn/ui, TradingView Lightweight Charts. Rust (PyO3) only after a profiler
proves a hot spot and an ADR approves it.

## Runs on the owner's daily laptop, natively on Windows (ADRs 0006, 0008, 0009)

Windows 11, i5-12500H, 16 GB RAM (often 70–80% used by other work), RTX 3050 4 GB. Native Windows
with uv and Python 3.12; no WSL2, no Docker. Repo at `A:\Quant Space\Quant Platform` (note the spaces: quote
every path); data and state in `QP_DATA_DIR` (default: the `qp-data` folder next to the repo folder,
`A:\Quant Space\qp-data`, outside the repo).

- **Cross-platform code.** Use `pathlib`, no shell-specific calls, no hard-coded drive letters.
  Scripts for the owner's machine are PowerShell in `scripts/windows/`. CI runs on Linux.
- **No always-on services.** One command, `qp run daily`, does the day's work and exits. Task
  Scheduler starts it (`scripts/windows/run_daily.ps1`).
- **Idempotent, catch-up, deferrable.** The run processes every pending trading session in order,
  exits in seconds if nothing is pending, holds a lock file, and can be deferred by Eco mode until
  its deadline (`config/modes.yaml`).
- **Light footprint.** Below-normal priority, at most 4 threads (`POLARS_MAX_THREADS`,
  `OMP_NUM_THREADS`), peak memory under 2 GB, 30-minute timeout. Research jobs started by the owner
  may use more, and Eco mode suspends them.
- **Modes (ADR 0009):** Away (broker holds AMO orders and GTT stops), Present (watcher while the
  laptop is on in market hours; may reduce or cancel, never add), Eco (everything non-essential
  pauses). The pre-open check may cancel or shrink pending orders on overnight news, never add.
- **One writer.** Only the daily run (and the Present watcher, for its own alert/cancel records)
  writes `state.duckdb`; the UI and notebooks open it read-only.

## Layout

```
src/qp/data/         ingestion, quality checks, Parquet store
src/qp/features/     feature store (every row has as_of)
src/qp/strategies/   one module per strategy; interface in base.py
src/qp/validation/   PROTECTED: costs, walk-forward, CPCV, deflated Sharpe, tear sheets
src/qp/decision/     meta-model, calibration, portfolio construction
src/qp/risk/         PROTECTED: pre-trade checks, drawdown ladder, kill switch
src/qp/execution/    OMS, paper engine, broker adapters (OpenAlgo)
src/qp/llm/          Claude news job, prompts, JSON schemas
src/qp/api/          FastAPI service for the UI
pipelines/           the daily and weekly run logic (`qp run daily`, `qp run weekly`)
scripts/windows/     setup, daily-run wrapper, check (PowerShell)
ui/                  Next.js app
research/            notebooks (never imported by src/)
tests/               unit, property, leakage, golden backtest
docs/                spec, ADRs, tickets, research, journal, proposals
```

## Commands

- `make setup` — install deps with uv
- `.\scripts\windows\check.ps1` (or `make check` on Linux/CI) — ruff + mypy + pytest; must pass
  before any PR
- `uv run pytest -q -m leakage` — leakage tests only; `uv run pytest -q -m golden` — golden backtest
- `uv run qp run daily` — the day's job (Task Scheduler runs it via `scripts\windows\run_daily.ps1`)

## Tone of outputs

Reports, tear sheets and PR descriptions are short and plain. Numbers with units. Say what failed
as clearly as what passed.
