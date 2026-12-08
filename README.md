# Quant Platform

A personal, autonomous quant trading platform for NSE cash equities and ETFs: research, validation,
paper trading and (later) live trading, built with Claude Code.

[![ci](https://github.com/Aryan-Bhendarkar/Quant-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryan-Bhendarkar/Quant-Platform/actions/workflows/ci.yml)

## Status

Early build (phase 0). Nothing trades yet, in paper or live.

| Area | State |
| --- | --- |
| Toolchain: uv, ruff, mypy --strict, pytest, pre-commit, CI | Built |
| Guard hook that keeps the coding agent out of risk, validation and settings files | Built, tested |
| Costs, data, strategies, validation, risk, execution | Planned: see the [build plan](docs/tickets/README.md) |

This is a personal project, not investment advice.

- Full spec: `docs/architecture/system-spec.md`
- Rules for Claude Code: `CLAUDE.md`
- Build plan: `docs/tickets/README.md`
- Decisions: `docs/adr/`

## Start here (native Windows, ADRs 0006, 0008, 0009)

The system runs as **one short job a day** plus, later, a tiny mode agent. No WSL2, no Docker, no
background services. Your laptop can sleep, shut down or go to class; the job catches up.

1. **Setup:** open PowerShell in `A:\Quant Platform` and run
   `Set-ExecutionPolicy -Scope Process Bypass; .\scripts\windows\setup.ps1`. It installs Python 3.12,
   dependencies and the pre-commit hook, creates `A:\qp-data\logs` and `.env`, and asks before
   installing Git or uv and before registering the daily scheduled task.
2. **Speed-up (once, Administrator PowerShell):** the Defender exclusion command the setup prints.
3. **Docker Desktop:** turn off "Start Docker Desktop when you sign in". This project does not need it.
4. **Git:** set `git config user.name` and `user.email`, and turn on branch protection for `main`
   (PR + CI + code-owner review). This repo is **public**: never commit secrets, market data, or
   reports that show positions or P&L.
5. **Secrets:** fill in `.env` yourself in an editor. Never paste keys into Claude.
6. **Missed-run alert (free):** a healthchecks.io check (weekdays, 26-hour grace) connected to
   Telegram or email; paste its ping URL into `.env` as `HEALTHCHECK_URL`.
7. **Claude Code:** install it for Windows, open PowerShell in this folder, run `claude`, then type
   `/next-ticket`.

## What runs when

| When | What | Laptop impact |
| --- | --- | --- |
| Weekdays 19:30, 07:30 and at log-on (catch-up) | `scripts\windows\run_daily.ps1` → `qp run daily` | A few minutes, below-normal priority, ≤ 2 GB RAM, 4 threads; exits in seconds if nothing is pending |
| Laptop on during market hours (later, P2-10) | Present-mode watcher | ~200–300 MB RAM, < 2% CPU; Eco switch stops it |
| ~08:30 on trading days, if on or woken on AC (live phase) | Pre-open news check | Under a minute |
| When you choose | Backtests, notebooks, GPU training | As heavy as you make it; Eco suspends them |
| When you choose | Dashboard and MLflow UI | Start and stop by hand |

## Daily commands

| Command | What it does |
| --- | --- |
| `.\scripts\windows\check.ps1` | Lint, type check and tests; must pass before every PR |
| `uv run pytest -q -m leakage` | Look-ahead and leakage tests |
| `/next-ticket` | Claude Code implements the next ticket on its own branch |
| `/new-strategy <idea>` | Hypothesis file + plug-in + one validation run |
| `/propose <change>` | Proposal for a protected-zone change (you apply it) |

## Owner mode

`src/qp/risk/`, `src/qp/validation/`, `config/`, the trial ledger and `.claude/` are protected: a
hook blocks Claude Code from editing them. For tickets marked **protected**, start Claude Code with
`$env:QP_OWNER_MODE=1; claude` (PowerShell) and review every line before merging. Never run the weekly research agent
in owner mode.
