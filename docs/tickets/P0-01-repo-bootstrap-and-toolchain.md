# P0-01: Repo bootstrap and toolchain

- Phase: 0
- Status: in-progress
- Depends on: none
- protected: no
- Spec: docs/architecture/system-spec.md §14

## Goal

A working Python project with the quality gates every later ticket relies on.

## Acceptance criteria

- [x] `pyproject.toml` with uv, Python 3.12, package `qp` under `src/`
- [x] `scripts\windows\check.ps1` and `make check` (ruff, mypy --strict on `src/`, pytest) both work; leakage and golden markers exist
- [x] pre-commit runs ruff and mypy
- [ ] GitHub Actions runs `make check` on every PR
- [x] `tests/test_protect_paths.py` passes (hook blocks protected edits, allows normal ones)

## Real-data check

- [ ] `check.ps1` passes on a clean clone on the Windows laptop, and CI passes on Linux.
