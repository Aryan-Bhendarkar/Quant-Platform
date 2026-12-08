# ADR 0010: Train ML models on the GPU, with XGBoost for boosted trees

- Status: accepted (supersedes the LightGBM parts of ADRs 0001 and 0004)
- Date: 2026-12-08

## Context
The owner wants ML work to use the laptop's GPU (RTX 3050, 4 GB). On 1,000,000 rows x 20 columns,
100 rounds, 4 threads (`scripts/windows/gpu_check.py`, one run each):

- XGBoost 3.4.1: 1.6 s on CUDA, 7.1 s on CPU.
- LightGBM 4.7.0: 3.3 s on CPU. The installed Windows package has no GPU support.

## Decision
Model training uses the GPU wherever the library supports it. XGBoost with `device='cuda'` is the
boosted-tree library for the meta-model and the cross-sectional ranker, in place of LightGBM.

## Consequences
- The device must be a setting with a CPU fallback: CI has no GPU.
- XGBoost can fall back to the CPU with only a warning; training code must check the device used.
- CPU and GPU fits may differ slightly. Log the device with each MLflow run and compare models
  trained on the same device.
- Data and models must fit in 4 GB of video memory.
- Steps without GPU support (for example scikit-learn calibration) stay on the CPU.
- GPU jobs must still pause in Eco mode.

## Alternatives considered
- Keep LightGBM on the CPU: fast enough in the test, but does not use the GPU.
- Build LightGBM with GPU support: needs a local compiler toolchain on every machine.
