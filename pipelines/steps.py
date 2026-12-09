"""The step registry for the daily run (system spec §8).

A step with `run=None` is not built yet: it is skipped, and so is every step that needs it.
Later tickets replace `None` with the real function.
"""

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from qp.data.update import update_day

MIN_FREE_BYTES = 1_000_000_000


@dataclass(frozen=True)
class Step:
    name: str
    run: Callable[[date], None] | None
    needs: tuple[str, ...] = ()


def default_steps(data_dir: Path) -> list[Step]:
    def health_check(_: date) -> None:
        free = shutil.disk_usage(data_dir).free
        if free < MIN_FREE_BYTES:
            raise RuntimeError(f"only {free / 1e9:.1f} GB free on the data drive")

    def market_data(session: date) -> None:
        update_day(data_dir, session)

    return [
        Step("health_check", health_check),
        Step("market_data", market_data, needs=("health_check",)),
        Step("quality_checks", None, needs=("market_data",)),
        Step("features", None, needs=("quality_checks",)),
        Step("news", None, needs=("health_check",)),
        Step("signals", None, needs=("features",)),
        Step("orders", None, needs=("signals",)),
        Step("reconciliation", None, needs=("orders",)),
        Step("report", None, needs=("health_check",)),
    ]
