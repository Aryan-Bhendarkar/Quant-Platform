# ADR 0008: Run natively on Windows, not in WSL2

- Status: accepted (supersedes the WSL2 parts of ADRs 0006 and 0007)
- Date: 2026-12-08

## Context
The repo lives at `A:\Quant Platform` on the owner's daily Windows laptop (16 GB RAM, already at
70–80% use). WSL2 runs a Linux VM that reserves memory, and reading Windows-drive files from inside
it is slow. The system now needs things that are native to Windows: Task Scheduler, a tray switch,
detecting sleep, battery and user activity. Every library we use ships Windows wheels (Polars,
DuckDB, NumPy, LightGBM, XGBoost with CUDA). Claude Code runs natively on Windows (Git for Windows
gives it Git Bash; without it, it uses PowerShell).

## Decision
Run everything natively on Windows with uv and Python 3.12. No WSL2 and no Docker for this project.
Scripts are PowerShell. Python code stays cross-platform (pathlib, no shell-specific calls) and CI
runs on Linux, so a later Linux server needs no rewrite.

## Consequences
- No VM memory overhead; the repo, virtualenv and data sit on native NTFS.
- Add Windows Defender exclusions for the repo, data folder and uv cache, or installs and test runs
  slow down a lot.
- Process priority uses Windows classes (BelowNormal for the daily run, Idle for research jobs in
  Eco mode) instead of `nice`.
- The hook must handle Windows paths (`A:\...`, any letter case) and the PowerShell tool.

## Alternatives considered
- WSL2: Linux parity, but VM memory, slow cross-drive file access and awkward Windows integration.
- Docker: more memory, no benefit for a single-user daily job.
