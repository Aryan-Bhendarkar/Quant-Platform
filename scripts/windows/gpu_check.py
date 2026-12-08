"""Toy fits that show which of XGBoost and LightGBM can train on this machine's GPU (P0-02).

Run: uv run --all-groups python scripts/windows/gpu_check.py
"""

import time

import lightgbm as lgb
import numpy as np
import xgboost as xgb

ROWS = 1_000_000
COLS = 20
ROUNDS = 100
THREADS = 4


def main() -> None:
    rng = np.random.default_rng(0)
    x = rng.standard_normal((ROWS, COLS)).astype(np.float32)
    y = (x[:, 0] + 0.5 * x[:, 1] * x[:, 2] + rng.standard_normal(ROWS) > 0).astype(np.int8)
    print(f"data: {ROWS:,} rows x {COLS} columns, {ROUNDS} rounds, {THREADS} threads")
    print(f"xgboost {xgb.__version__}, lightgbm {lgb.__version__}")

    for device in ("cpu", "cuda"):
        start = time.perf_counter()
        booster = xgb.train(
            {"objective": "binary:logistic", "device": device, "nthread": THREADS},
            xgb.DMatrix(x, label=y),
            num_boost_round=ROUNDS,
        )
        elapsed = time.perf_counter() - start
        # XGBoost can fall back to the CPU with only a warning, so check what it really used.
        used = "cuda" if '"device":"cuda' in booster.save_config() else "cpu"
        print(f"xgboost  requested={device:<4} used={used:<4} {elapsed:6.1f} s")

    for device in ("cpu", "gpu"):
        start = time.perf_counter()
        try:
            lgb.train(
                {
                    "objective": "binary",
                    "device_type": device,
                    "num_threads": THREADS,
                    "verbosity": -1,
                },
                lgb.Dataset(x, label=y),
                num_boost_round=ROUNDS,
            )
        except lgb.basic.LightGBMError as error:
            print(f"lightgbm requested={device:<4} failed: {error}")
            continue
        print(f"lightgbm requested={device:<4} {time.perf_counter() - start:6.1f} s")


if __name__ == "__main__":
    main()
