# ADR 0001: Python for the engine, TypeScript for the UI, Rust only for proven hot spots

- Status: accepted
- Date: 2026-12-08

## Context
The system trades daily bars and sends a few orders a day, so order-path latency does not affect
returns. The real bottleneck is research throughput: thousands of backtests and model fits on a
laptop (i5-12500H, 16 threads, RTX 3050 4 GB). Firms use C++/Rust for microsecond trading and
Python for research.

## Decision
Python 3.12 for all engine code, with Polars, DuckDB, Numba, vectorbt, LightGBM on the CPU and XGBoost on the GPU for speed.
TypeScript (Next.js) for the UI. Rust via PyO3 only when a profiler shows a hot spot and a new ADR
approves it. No C++ or Go.

## Consequences
One language for research and production, so research code moves to production without a rewrite.
Must avoid slow pure-Python loops in hot paths (use Polars expressions or Numba).

## Alternatives considered
- Rust core: faster loops, but slower development and no gain for daily trading.
- C++: same as Rust with more memory-safety risk.
- Go: good for services, weak data-science ecosystem.
