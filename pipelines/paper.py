"""What the paper OMS needs from the data layer (`qp.execution` may not import `qp.data`).

Not called by the daily run: wiring orders into `qp run daily` is phase 2.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date
from pathlib import Path

from qp.data.nse_mcp import close_verification
from qp.execution.types import CloseCheck


def close_check(data_dir: Path, session: date, symbols: Collection[str]) -> CloseCheck:
    """Ask `close_verification` about every symbol whose close of `session` is to be used. Live
    gating only: it has no as-of, so never use it to replay past decisions (ADR 0024)."""
    found = close_verification(data_dir, session, symbols)
    return CloseCheck(session, frozenset(symbols), dict(found.unverified))
