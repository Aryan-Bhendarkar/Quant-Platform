# Laptop setup (P0-02)

Measured on 2026-12-08. Windows 11, i5-12500H, 16 GB RAM, RTX 3050 Laptop GPU (4 GB).

## Versions

| Tool | Version |
| --- | --- |
| Git | 2.47.1 |
| uv | 0.9.14 |
| Python | 3.12.12 |
| Claude Code | 2.1.126 |
| NVIDIA driver | 610.91 |
| XGBoost | 3.4.1 |
| LightGBM | 4.7.0 |

## State

- Data folder `A:\qp-data` exists.
- Scheduled task "QuantPlatform Daily Run" is registered with 3 triggers.
- The protect-paths hook blocked a test write to `config/_hook_probe.txt`; no file was created.
- `run_daily.ps1` failed at its "not built yet" check under Windows PowerShell 5.1. Fixed; it now
  logs one line and exits 0. Tested by hand, not yet through Task Scheduler.

## Toy fits

`uv run --all-groups python scripts/windows/gpu_check.py`: 1,000,000 rows x 20 columns,
100 rounds, 4 threads. One run each.

| Library | CPU | GPU |
| --- | --- | --- |
| XGBoost | 7.1 s | 1.6 s (`device='cuda'`, confirmed used) |
| LightGBM | 3.3 s | not available: the installed package is built without GPU support |

## Check time (`check.ps1`, three runs)

| Defender exclusions | Run 1 | Run 2 | Run 3 |
| --- | --- | --- | --- |
| Before | 7.3 s | 11.1 s | 10.9 s |
| After | pending | | |

## Manual steps (pending)

- Idle RAM before turning off Docker autostart: pending.
- Docker Desktop autostart turned off: pending (it was on when measured).
- Defender exclusions for the repo, data folder and uv cache: pending (needs Administrator).
- Idle RAM after: pending.
