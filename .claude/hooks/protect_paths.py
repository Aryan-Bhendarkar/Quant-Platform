#!/usr/bin/env python3
"""PreToolUse hook: keep Claude Code out of the protected zone.

Blocks (exit code 2, reason on stderr):
  - Edit / Write / MultiEdit / NotebookEdit on a protected path
  - Read of any .env file
  - Bash or PowerShell commands that touch a protected path with a writing command, or read .env

Works with Linux and Windows paths (A:\\Quant Platform\\..., any letter case).

Owner override: start Claude Code from a shell where QP_OWNER_MODE=1 is set. The agent cannot set
this for the hook, because hooks run in Claude Code's own environment, not in the Bash tool's.

This is a guard rail, not a vault: branch protection and CODEOWNERS on GitHub are the second layer.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import PurePosixPath

PROTECTED_PREFIXES = (
    "src/qp/risk/",
    "src/qp/validation/",
    "config/",
    ".claude/hooks/",
    # a package of the same name would be imported instead of the protected file
    "src/qp/decision/limits/",
    "src/qp/decision/stops/",
)
PROTECTED_FILES = (
    "docs/research/trial_ledger.csv",
    ".claude/settings.json",
    # the position limits and the disaster stop: rules as much as `qp.risk` is
    "src/qp/decision/limits.py",
    "src/qp/decision/stops.py",
)
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
SHELL_WRITE_PATTERN = re.compile(
    r"(>|\btee\b|\bsed\s+-i|\bperl\s+-[a-z]*i|\bmv\b|\bcp\b|\brm\b|\btruncate\b|\bchmod\b|"
    r"\bgit\s+(checkout|restore|rm|mv)\b|\bln\b|\bdd\b|\binstall\b|open\(.+['\"]w|"
    r"\b(set|add|clear)-content\b|\bout-file\b|\b(remove|move|copy|new|rename)-item\b|"
    r"\b(sc|ac|ri|del|erase|ren|ni|copy|move)\b)",
    re.IGNORECASE,
)
# the folder itself, a glob in it, or one of the two rule files named after a `cd` into it
DECISION_PATTERN = re.compile(
    r"src/qp/decision(/?($|[\s'\";|&)])|/\S*\*|.*\b(limits|stops)\.py)", re.DOTALL
)
ENV_FILE_PATTERN = re.compile(r"(^|[\s/'\"=])\.env(\.[\w.-]+)?($|[\s'\";|&)])")


def project_root() -> str:
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def relative(path: str, root: str) -> str:
    """Return path relative to the project root: forward slashes, lower case (Windows paths are
    case-insensitive, so 'Config/' must not slip past 'config/')."""
    p = path.replace("\\", "/").lower()
    r = root.replace("\\", "/").rstrip("/").lower() + "/"
    if p.startswith(r):
        p = p[len(r):]
    # Windows opens `x.py.`, `x.py ` and `x.py::$DATA` as `x.py`. The stream suffix is only cut at
    # the end, so a later `..` is still seen.
    p = re.sub(r"(?<=[^./ ])[ .]+(?=/|$)", "", re.sub(r"::\$[^/]*$", "", p))
    p = str(PurePosixPath(p))
    while p.startswith("./"):
        p = p[2:]
    return p


def is_env_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return (name == ".env" or name.startswith(".env.")) and name != ".env.example"


def is_protected(rel: str) -> bool:
    if ".." in PurePosixPath(rel).parts:
        return True  # refuse anything that climbs out; cannot verify it
    if rel in PROTECTED_FILES or is_env_file(rel):
        return True
    return any(rel.startswith(prefix) or rel + "/" == prefix for prefix in PROTECTED_PREFIXES)


def block(reason: str) -> None:
    print(
        f"BLOCKED by protect_paths hook: {reason}\n"
        "This path is in the protected zone (see CLAUDE.md rule 6). "
        "Write a proposal in docs/proposals/ instead and stop.",
        file=sys.stderr,
    )
    sys.exit(2)


def check_shell(command: str) -> None:
    command = command.replace("\\", "/").lower()
    mentions_env = bool(ENV_FILE_PATTERN.search(command)) and ".env.example" not in command
    if mentions_env:
        block("shell command touches a .env file")
    if not SHELL_WRITE_PATTERN.search(command):
        return
    targets = list(PROTECTED_PREFIXES) + list(PROTECTED_FILES)
    for target in targets:
        if target.rstrip("/") in command:
            block(f"shell command may write to protected path '{target}'")
    if DECISION_PATTERN.search(command):
        block("shell command may write to the protected files in src/qp/decision")


def main() -> None:
    if os.environ.get("QP_OWNER_MODE") == "1":
        sys.exit(0)
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)  # not our event shape; let Claude Code handle it

    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input", {}) or {}
    root = event.get("cwd") or project_root()

    if tool in WRITE_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if path and is_protected(relative(path, root)):
            block(f"{tool} on '{relative(path, root)}'")
    elif tool == "Read":
        path = tool_input.get("file_path", "")
        if path and is_env_file(relative(path, root)):
            block("reading a .env file")
    elif tool in SHELL_TOOLS:
        check_shell(tool_input.get("command", ""))

    sys.exit(0)


if __name__ == "__main__":
    main()
