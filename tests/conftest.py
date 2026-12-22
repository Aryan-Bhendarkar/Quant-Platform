"""Shared fixtures."""

from collections.abc import Iterator

import pytest

from qp.data import nse_web


@pytest.fixture(autouse=True)
def _no_refusal_leaks_between_tests(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts like a new process: no NSE refusal held in memory, and no real data folder
    that a faked refusal could be written into (tests that need one set their own)."""
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    nse_web.forget_refusal_in_memory()
    yield
    nse_web.forget_refusal_in_memory()
