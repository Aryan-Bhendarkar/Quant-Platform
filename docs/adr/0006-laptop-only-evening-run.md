# ADR 0006: Laptop-only operation with one catch-up evening run

- Status: accepted (refines ADR 0003; its WSL2 details are superseded by ADR 0008: native Windows,
  below-normal process priority instead of nice/ionice)
- Date: 2026-12-08

## Context
The owner's only machine for now is his daily college and ML laptop (i5-12500H, 16 GB RAM,
RTX 3050 4 GB, Windows + WSL2, Docker Desktop installed). RAM already sits at 70–80% in normal use.
The laptop is often closed, asleep or in a bag, including during market hours. The system trades
daily bars, so it does not need to watch the market live.

## Decision
1. **One daily job, not services.** `qp run daily` does everything (data, quality checks,
   features, news, signals, decisions, paper fills, report) and exits. Nothing runs between jobs.
2. **Decide after the close, trade at the next open.** Decisions use the official close of the
   last completed session. Orders target the next session's open: paper fills at the next open
   plus slippage; live orders (later) go as after-market orders (AMO). Backtests use the same
   close-to-next-open convention. The laptop never needs to be on during market hours.
3. **Catch-up and idempotence.** Windows Task Scheduler starts the job at 19:30 on weekdays, at
   log-on, and at 07:30; "run as soon as possible after a missed start" is on. The job processes
   every pending trading day in order and exits in seconds if nothing is pending. A lock file stops
   two runs at once.
4. **Low impact.** The job runs at lowest CPU and disk priority (`nice 19`, `ionice idle`), with 4
   threads for Polars/NumPy, a 30-minute timeout and about 2 GB peak memory.
5. **No database server.** State (signals, decisions, orders, fills, audit) lives in one DuckDB
   file; market data in Parquet. Postgres, Prefect and Docker are not used until a server exists.
6. **Missed-run alert.** Each successful run pings a free healthchecks.io check; if no ping arrives
   in 26 hours on a trading day, it alerts by Telegram or email. Daily summaries go to Telegram.
7. **On-demand tools.** The dashboard, MLflow UI and research notebooks start only when the owner
   runs them, and stop when closed.

## Consequences
- The laptop only needs to be on for a few minutes once between 16:30 and 08:30. Missing a whole
  day delays one rebalance by a day; the next run catches up.
- Fills at the next open differ from fills at a mid-day price; the cost model and backtests must
  use the same convention (they do).
- No live Telegram `/kill` listener in this phase; `qp kill` on the laptop sets the halt flag.
  Paper trading needs nothing more.
- Moving to a server later changes only scheduling and the state store, not strategy code.

## Alternatives considered
- Always-on services on the laptop: 2–3 GB RAM used all day and missed runs whenever it sleeps.
- Spare phone as server: Android kills background work, heat and battery risk.
- i3 home laptop or cloud server now: not needed until paper results justify it.
