"""The live gateway (ADR 0003). Refuses everything.

It is disabled unless the mode is live, and in live mode it still refuses: OpenAlgo is not
installed and the repo holds none of its documentation, so no call to it can be written without
guessing (CLAUDE.md, "Don't guess APIs"). Nothing here touches the network.
"""

from __future__ import annotations

from qp.execution.types import AdapterDisabled


class OpenAlgoAdapter:
    dedupes_client_ids = False  # not known, so assume not

    def __init__(self, mode: str) -> None:
        if mode != "live":
            raise AdapterDisabled(f"OpenAlgo is for live mode only, not {mode!r}")
        raise AdapterDisabled("OpenAlgo's API has not been verified: the adapter is not built")
