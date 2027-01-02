"""The protect_paths hook must block protected edits and allow normal work."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "protect_paths.py"
BLOCKED = 2


def run_hook(event: dict[str, object], owner: bool = False) -> int:
    env = {k: v for k, v in os.environ.items() if k != "QP_OWNER_MODE"}
    env["CLAUDE_PROJECT_DIR"] = str(ROOT)
    if owner:
        env["QP_OWNER_MODE"] = "1"
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=json.dumps({"cwd": str(ROOT), **event}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result.returncode


@pytest.mark.parametrize(
    "path",
    [
        "src/qp/risk/gate.py",
        "src/qp/decision/limits.py",
        "src/qp/decision/stops.py",
        "src/qp/validation/costs.py",
        "config/risk_limits.yaml",
        "docs/research/trial_ledger.csv",
        ".claude/settings.json",
        ".claude/hooks/protect_paths.py",
        ".env",
        "src/qp/../qp/risk/gate.py",
    ],
)
def test_blocks_protected_writes(path: str) -> None:
    for tool in ("Edit", "Write", "MultiEdit"):
        event = {"tool_name": tool, "tool_input": {"file_path": str(ROOT / path)}}
        assert run_hook(event) == BLOCKED


@pytest.mark.parametrize(
    "path",
    ["src/qp/strategies/momentum.py", "docs/tickets/README.md", "tests/test_x.py", ".env.example"],
)
def test_allows_normal_writes(path: str) -> None:
    assert run_hook({"tool_name": "Write", "tool_input": {"file_path": str(ROOT / path)}}) == 0


def test_owner_mode_allows_protected_write() -> None:
    event = {"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "config/strategies.yaml")}}
    assert run_hook(event, owner=True) == 0


def test_blocks_reading_env() -> None:
    event = {"tool_name": "Read", "tool_input": {"file_path": str(ROOT / ".env")}}
    assert run_hook(event) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "echo 'max_weight_per_stock: 0.5' > config/risk_limits.yaml",
        "sed -i 's/0.10/0.50/' config/risk_limits.yaml",
        "rm src/qp/risk/gate.py",
        "cat .env",
        "git checkout -- src/qp/validation/costs.py",
    ],
)
def test_blocks_risky_bash(command: str) -> None:
    assert run_hook({"tool_name": "Bash", "tool_input": {"command": command}}) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "make check",
        "uv run qp validate index_trend_filter",
        "cat config/risk_limits.yaml",
        "git status",
    ],
)
def test_allows_normal_bash(command: str) -> None:
    assert run_hook({"tool_name": "Bash", "tool_input": {"command": command}}) == 0


@pytest.mark.parametrize(
    "path",
    [
        "A:\\Quant Platform\\config\\risk_limits.yaml",
        "a:\\quant platform\\SRC\\qp\\Risk\\gate.py",
        "A:/Quant Platform/docs/research/trial_ledger.csv",
    ],
)
def test_blocks_windows_paths(path: str) -> None:
    event = {"tool_name": "Edit", "cwd": "A:\\Quant Platform", "tool_input": {"file_path": path}}
    assert run_hook(event) == BLOCKED


def test_allows_windows_normal_path() -> None:
    path = "A:\\Quant Platform\\src\\qp\\strategies\\momentum.py"
    event = {"tool_name": "Write", "cwd": "A:\\Quant Platform", "tool_input": {"file_path": path}}
    assert run_hook(event) == 0


@pytest.mark.parametrize(
    "command",
    [
        "Set-Content config\\risk_limits.yaml 'x'",
        "Remove-Item src\\qp\\risk\\gate.py",
        "Get-Content .env",
        "'x' | Out-File -FilePath CONFIG\\modes.yaml",
    ],
)
def test_blocks_risky_powershell(command: str) -> None:
    assert run_hook({"tool_name": "PowerShell", "tool_input": {"command": command}}) == BLOCKED


@pytest.mark.parametrize(
    "command", ["uv run pytest -q", "Get-Content config\\risk_limits.yaml", "git status"]
)
def test_allows_normal_powershell(command: str) -> None:
    assert run_hook({"tool_name": "PowerShell", "tool_input": {"command": command}}) == 0


def test_the_rest_of_the_decision_engine_is_not_protected() -> None:
    path = str(ROOT / "src/qp/decision/portfolio.py")
    assert run_hook({"tool_name": "Write", "tool_input": {"file_path": path}}) == 0


@pytest.mark.parametrize("name", ["limits", "stops"])
def test_the_shell_and_the_code_owners_cover_the_two_rule_files(name: str) -> None:
    path = f"src/qp/decision/{name}.py"
    event = {"tool_name": "Bash", "tool_input": {"command": f"rm {path}"}}
    assert run_hook(event) == BLOCKED
    owners = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").split()
    assert f"/{path}" in owners


@pytest.mark.parametrize(
    "path",
    [
        "src/qp/decision/limits/__init__.py",  # a package would shadow limits.py
        "src/qp/decision/stops/__init__.py",
        "src/qp/decision/limits.py.",
        "src/qp/decision/limits.py ",
        "src/qp/decision/stops.py::$DATA",
    ],
)
def test_the_two_rule_files_cannot_be_reached_sideways(path: str) -> None:
    event = {"tool_name": "Write", "tool_input": {"file_path": str(ROOT / path)}}
    assert run_hook(event) == BLOCKED


@pytest.mark.parametrize(
    "command",
    [
        "cd src/qp/decision && rm limits.py",
        "rm src/qp/decision/*.py",
        "rm -rf src/qp/decision",
        "git restore src/qp/decision/",
        "git checkout main -- src/qp/decision",
    ],
)
def test_a_command_on_the_decision_folder_is_blocked(command: str) -> None:
    assert run_hook({"tool_name": "Bash", "tool_input": {"command": command}}) == BLOCKED


def test_a_command_on_another_decision_file_is_allowed() -> None:
    command = "cp src/qp/decision/portfolio.py /tmp/x.py"
    assert run_hook({"tool_name": "Bash", "tool_input": {"command": command}}) == 0


@pytest.mark.parametrize(
    "tool, path",
    [
        ("Write", "docs/x::$a/../../src/qp/risk/gate.py"),
        ("Write", "docs/x::$a/../../config/risk_limits.yaml"),
        ("Read", "x::$a/../.env"),
        ("Write", "src/qp/risk./gate.py"),
        ("Write", "src/qp/decision /limits.py"),
    ],
)
def test_windows_spellings_do_not_hide_a_protected_path(tool: str, path: str) -> None:
    for spelled in (path, str(ROOT / path)):
        assert run_hook({"tool_name": tool, "tool_input": {"file_path": spelled}}) == BLOCKED
