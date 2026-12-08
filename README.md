# Quant Platform

[![ci](https://github.com/Aryan-Bhendarkar/Quant-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryan-Bhendarkar/Quant-Platform/actions/workflows/ci.yml)

A systematic trading platform for Indian cash equities and ETFs (NSE, delivery only, daily bars),
designed to take a strategy from research through validation and paper trading to, later, live
trading with small capital.

> **Status: early build (phase 0).** The engineering foundation is in place. Nothing trades yet, in
> paper or live. This is a personal project, not investment advice.

## Design principles

- **No look-ahead:** decisions use the last completed session's close and trade at the next open.
- **No survivorship bias:** universes come from point-in-time index membership.
- **Costs and tax always on:** every backtest reports after-tax returns.
- **Multiple-testing control:** every experiment is logged and counted in the deflated Sharpe ratio;
  a locked holdout is opened once.
- **Risk engine has the final word:** deterministic checks, a drawdown ladder and a kill switch.
- **One code path:** the same strategy code runs in backtest, paper and live.

## Architecture

```
market data, filings -> quality checks -> point-in-time store -> feature store
  -> strategies (validated only) -> portfolio construction -> risk engine
  -> paper engine / broker execution -> ledger and reconciliation
```

Details: [system spec](docs/architecture/system-spec.md) and [decision records](docs/adr/).

## Progress

| Area | State |
| --- | --- |
| Toolchain: uv, ruff, mypy --strict, pytest, pre-commit, CI | Built |
| Protected-zone guard for risk, validation and settings files | Built, tested |
| Costs, data, strategies, validation, risk, execution | Planned: [build plan](docs/tickets/README.md) |

**Stack:** Python 3.12 and uv today; Polars, DuckDB, vectorbt, XGBoost (GPU), MLflow and FastAPI are
planned as their modules are built.

## Development

```bash
uv sync --group dev
make check          # Linux: ruff, mypy, pytest
```

On Windows run `.\scripts\windows\check.ps1`. Changes go through a branch and a pull request with
passing CI.

## Running it (Windows)

The system is designed as one short daily job with no background services (ADRs 0006, 0008, 0009).

1. Run `Set-ExecutionPolicy -Scope Process Bypass; .\scripts\windows\setup.ps1`. It installs
   Python 3.12, dependencies and the pre-commit hook, creates the data folder and `.env`, and asks
   before installing Git or uv and before registering the daily scheduled task.
2. Optionally run the Defender exclusion command that setup prints (Administrator PowerShell).
3. Fill in `.env` in an editor. It is git-ignored.
4. For missed-run alerts, create a healthchecks.io check (weekdays, 26-hour grace) and set its URL
   as `HEALTHCHECK_URL` in `.env`.

This repository is public: never commit secrets, market data, or reports that show positions or P&L.

## Protected zone

`src/qp/risk/`, `src/qp/validation/`, `config/`, the trial ledger and the guard itself are read-only
for AI coding assistants; a hook enforces this and every change needs the owner's review
([ADR 0005](docs/adr/0005-protected-zone.md)). Workflow rules for assistants are in
[CLAUDE.md](CLAUDE.md).
