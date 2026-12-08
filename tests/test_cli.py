"""`qp run daily` from the command line."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from pipelines import notify
from qp import cli
from qp.data import calendar


def test_missing_data_dir_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QP_DATA_DIR", raising=False)
    result = CliRunner().invoke(cli.app, ["run", "daily"])
    assert result.exit_code == 1
    assert "QP_DATA_DIR" in result.output


def test_missing_holiday_file_fails_and_alerts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    messages: list[str] = []
    monkeypatch.setenv("QP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(calendar, "HOLIDAYS_FILE", tmp_path / "absent.toml")
    monkeypatch.setattr(notify, "telegram", messages.append)
    result = CliRunner().invoke(cli.app, ["run", "daily"])
    assert result.exit_code == 1
    assert "holiday file" in messages[-1]
