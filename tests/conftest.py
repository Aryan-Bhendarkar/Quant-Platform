"""Shared fixtures."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from qp.data import nse_mcp, nse_web
from qp.validation import guard, holdout

# These read the owner's real store through QP_DATA_DIR. Every other test starts without it.
REAL_DATA_MODULES = frozenset({"test_security_master", "test_universe"})


@pytest.fixture(autouse=True)
def _no_refusal_leaks_between_tests(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Each test starts like a new process, with no NSE refusal held in memory. A refusal can only
    be written or cleared under pytest's own temporary folder, never in a real data folder."""
    if request.module.__name__.rsplit(".", 1)[-1] not in REAL_DATA_MODULES:
        monkeypatch.delenv("QP_DATA_DIR", raising=False)
    allowed = tmp_path_factory.getbasetemp().resolve()

    def guarded(function: Any) -> Any:
        def call(data_dir: Path, *args: Any, **kwargs: Any) -> Any:
            if not data_dir.resolve().is_relative_to(allowed):
                raise AssertionError(f"{data_dir} is outside the test folders")
            return function(data_dir, *args, **kwargs)

        return call

    monkeypatch.setattr(nse_web, "record_block", guarded(nse_web.record_block))
    monkeypatch.setattr(nse_web, "clear_block", guarded(nse_web.clear_block))
    monkeypatch.setattr(nse_mcp, "record_block", guarded(nse_mcp.record_block))
    monkeypatch.setattr(nse_mcp, "clear_block", guarded(nse_mcp.clear_block))
    nse_web.forget_refusal_in_memory()
    nse_mcp.forget_refusal_in_memory()
    yield
    nse_web.forget_refusal_in_memory()
    nse_mcp.forget_refusal_in_memory()


@pytest.fixture(autouse=True)
def _no_test_counts_a_real_trial(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The default ledger is a file that does not exist: a test that runs `qp validate` makes its
    own. `qp.validation.ledger` also refuses to write the real one while pytest runs."""
    monkeypatch.setenv("QP_LEDGER_FILE", str(tmp_path_factory.getbasetemp() / "no-ledger.csv"))


@pytest.fixture(autouse=True)
def _tests_may_call_uncapped_loaders(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The requesting test file counts as ingestion, so data tests can read their own synthetic
    stores. The refusal tests call the loaders from code compiled as a notebook instead. No test
    reaches the real ledger through `open_once`."""
    own = guard._normal(str(request.path))
    monkeypatch.setattr(guard, "OPERATIONAL", guard.OPERATIONAL | {own})
    missing = tmp_path_factory.getbasetemp() / "no-holdout-ledger.csv"
    monkeypatch.setattr(holdout, "_ledger_file", lambda: missing)
