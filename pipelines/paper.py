"""What the paper OMS needs from the data layer (`qp.execution` may not import `qp.data`).

Not called by the daily run: wiring orders into `qp run daily` is phase 2.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
from pathlib import Path

from qp.data.nse_mcp import NO_CLOSE, close_verification
from qp.execution.types import CloseCheck
from qp.validation.guard import require_operational


def close_check(data_dir: Path, session: date, symbols: Collection[str]) -> CloseCheck:
    """Ask `close_verification` about every symbol whose close of `session` is to be used. Live
    gating only: it has no as-of, so never use it to replay past decisions (ADR 0024). Only an
    operational caller may ask: this file may read the holdout, so it must not do so for others."""
    require_operational("close_check")
    found = close_verification(data_dir, session, symbols)
    return CloseCheck(session, frozenset(symbols), dict(found.unverified))


def unchecked_sessions(data_dir: Path, sessions: Sequence[date], held: Collection[str]) -> int:
    """How many of the latest `sessions` (oldest first, ending at the last one) in a row have a
    `held` close that is still unchecked. Judged as known now, so a file or a check that arrives
    late ends the count. A name with no close on a session that has prices did not trade: that is
    fix 11's case, not this one. Give at least `qp.risk.marks.UNCHECKED_LIMIT` sessions."""
    require_operational("close_check")
    count = 0
    for session in reversed(sessions):
        if not held:
            break
        found = close_verification(data_dir, session, held).unverified
        traded = [s for s, why in found.items() if why != NO_CLOSE]
        if not traded and close_verification(data_dir, session).asked:
            break
        count += 1
    return count
