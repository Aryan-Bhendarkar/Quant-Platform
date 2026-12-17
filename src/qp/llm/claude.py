"""One `claude -p` call on the owner's subscription, locked down (ADR 0018).

Text given to the model is untrusted (filings, web pages), so a call gets no tools unless the
caller names them, loads no user or project settings, hooks or MCP servers, and runs in an empty
folder. The API-key variables are removed so a stray key cannot turn this into billed API use;
`--bare` is not used because it authenticates only with a key.
"""

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

# pinned: features are stored per prompt version, so the model must not change under it
MODEL: Final = "claude-sonnet-5-5"
TIMEOUT_SECONDS: Final = 300
# The child gets only what the CLI needs to start and find the owner's login: no broker or
# Telegram secrets from .env, and no variable that could point it at billed API use.
ENVIRONMENT: Final = frozenset(
    {
        "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PROGRAMFILES",
        "PROGRAMDATA", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "USERNAME", "HOMEDRIVE",
        "HOMEPATH", "HOME", "TEMP", "TMP", "LANG", "CLAUDE_CONFIG_DIR",
    }
)  # fmt: skip
READ_ONLY_TOOLS: Final = frozenset({"WebSearch"})


class ClaudeError(Exception):
    """The call failed, timed out, hit a plan limit or returned no structured output."""


@dataclass(frozen=True)
class Reply:
    output: dict[str, Any]
    model_id: str
    duration_ms: int
    web_searches: int = 0


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def ask(
    system: str,
    text: str,
    schema: dict[str, Any],
    *,
    tools: Sequence[str] = (),
    runner: Runner | None = None,
    timeout: int = TIMEOUT_SECONDS,
) -> Reply:
    """Send `text` (on stdin, never on the command line) and return the schema-shaped answer."""
    if refused := sorted(set(tools) - READ_ONLY_TOOLS):
        raise ClaudeError(f"tools not allowed for untrusted input: {refused}")
    executable = shutil.which("claude")
    if executable is None:
        raise ClaudeError("the claude command is not on PATH")
    argv = [
        executable, "-p",
        "--tools", ",".join(tools),
        "--setting-sources", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--model", MODEL,
        "--system-prompt", system,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]  # fmt: skip
    if tools:
        argv += ["--allowedTools", ",".join(tools)]
    env = {k: v for k, v in os.environ.items() if k.upper() in ENVIRONMENT}
    try:
        with tempfile.TemporaryDirectory() as folder:
            done = (runner or subprocess.run)(
                argv, input=text, capture_output=True, text=True, encoding="utf-8",
                env=env, cwd=folder, timeout=timeout, check=False,
            )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClaudeError(f"{type(error).__name__}: {error}") from error
    try:
        body = json.loads(done.stdout)
    except json.JSONDecodeError as error:
        raise ClaudeError(f"exit {done.returncode}: {done.stderr[:200]}") from error
    output = body.get("structured_output")
    if done.returncode != 0 or body.get("is_error") or not isinstance(output, dict):
        raise ClaudeError(f"exit {done.returncode}: {str(body.get('result'))[:200]}")
    usage = body.get("modelUsage") or {}
    searches = sum(int(u.get("webSearchRequests") or 0) for u in usage.values())
    model_id = ",".join(sorted(usage)) or MODEL
    return Reply(output, model_id, int(body.get("duration_ms") or 0), searches)
