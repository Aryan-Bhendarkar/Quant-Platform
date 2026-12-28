"""The live adapter cannot be used: not in paper, and not verified for live (P1-09)."""

from __future__ import annotations

import pytest

from qp.execution.openalgo import OpenAlgoAdapter
from qp.execution.types import AdapterDisabled


@pytest.mark.parametrize("mode", ["paper", "backtest", "", "LIVE"])
def test_it_is_disabled_unless_the_mode_is_live(mode: str) -> None:
    with pytest.raises(AdapterDisabled, match="live"):
        OpenAlgoAdapter(mode)


def test_in_live_mode_it_refuses_because_the_api_is_not_verified() -> None:
    with pytest.raises(AdapterDisabled, match="not been verified"):
        OpenAlgoAdapter("live")
