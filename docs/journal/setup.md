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
  logs one line and exits 0. Task Scheduler ran it at log-on after a restart (result 0).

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
| After | 13.0 s | 12.9 s | 7.1 s |

No measurable difference at this project size: both sets range from about 7 to 13 s.

## Manual steps

- Done: Defender exclusions for the repo, data folder and uv cache (added by the owner; not
  readable without Administrator rights, so not re-checked).
- Idle RAM before: 7.7 to 8 GB used, with Docker autostart still on and Docker Desktop failing to
  start, so Docker was not running for this reading.
- Idle RAM after a restart with the changes below: 7.6 GB used, both WSL distros stopped.
- Done: Docker Desktop autostart is off (setting unchecked, sign-in entry disabled).
- Fixed: Docker Desktop failed to start because `%USERPROFILE%\.docker\daemon.json` held only null
  bytes. It runs again. The project does not use Docker.
- Done: the Ubuntu WSL distro was starting because it was VS Code's default terminal; the default is
  now PowerShell.
