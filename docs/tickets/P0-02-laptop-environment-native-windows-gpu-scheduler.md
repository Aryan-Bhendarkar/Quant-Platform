# P0-02: Laptop environment: native Windows, GPU, scheduler

- Phase: 0
- Status: in-progress
- Depends on: P0-01
- protected: no
- Spec: docs/architecture/system-spec.md §14, ADRs 0006 and 0008

## Goal

The laptop is set up once, reproducibly, and stays light for daily college and ML work.

## Acceptance criteria

- [x] `scripts\windows\setup.ps1` run: Git, uv, Python 3.12 and dependencies installed; `A:\qp-data` created; scheduled task registered
- [ ] Defender exclusions added for the repo, data folder and uv cache; `check.ps1` time recorded before and after
- [x] `nvidia-smi` works and XGBoost trains a toy model with `device='cuda'` (LightGBM runs on the CPU threads)
- [ ] Docker Desktop no longer starts at sign-in; idle RAM before and after recorded
- [x] Claude Code runs natively in the repo and the protect-paths hook blocks a test edit to `config/`
- [ ] Result written to `docs/journal/setup.md` (versions, any manual steps)

## Real-data check

- [ ] A 1-million-row LightGBM toy fit runs on the GPU; time recorded in the setup note.
