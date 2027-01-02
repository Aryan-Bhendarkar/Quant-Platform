"""What the paper OMS needs from the data layer (`qp.execution` may not import `qp.data`).

Not called by the daily run: wiring orders into `qp run daily` is phase 2.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
from itertools import pairwise
from pathlib import Path

from qp.data.nse_mcp import close_verification
from qp.execution.types import CloseCheck
from qp.risk.marks import UNCHECKED_LIMIT
from qp.validation.guard import require_operational


def close_check(data_dir: Path, session: date, symbols: Collection[str]) -> CloseCheck:
    """Ask `close_verification` about every symbol whose close of `session` is to be used. Live
    gating only: it has no as-of, so never use it to replay past decisions (ADR 0024). Only an
    operational caller may ask: this file may read the holdout, so it must not do so for others."""
    require_operational("close_check")
    found = close_verification(data_dir, session, symbols)
    return CloseCheck(session, frozenset(symbols), dict(found.unverified))


def unchecked_sessions(
    data_dir: Path, sessions: Sequence[date], held: Collection[str]
) -> int | None:
    """How many of the latest `sessions` (oldest first, ending at the last one) in a row have a
    `held` close that is still unchecked. Judged as known now, so a file or a check that arrives
    late ends the count. A name with no close on a session whose official file is held did not
    trade: that is fix 11's case, not this one. Without the file nothing says so, and the session
    counts. None, which stops trading, for fewer than `UNCHECKED_LIMIT` sessions or ones not in
    order."""
    require_operational("close_check")
    if len(sessions) < UNCHECKED_LIMIT or any(a >= b for a, b in pairwise(sessions)):
        return None
    count = 0
    for session in reversed(sessions):
        if not held:
            break
        found = close_verification(data_dir, session, held)
        if not found.unverified or (found.official_day and not found.traded_unverified):
            break
        count += 1
    return count
