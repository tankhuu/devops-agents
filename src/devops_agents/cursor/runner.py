"""Run the Cursor CLI (`agent -p`) headless. Only the read-only modes plan and ask are exposed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from devops_agents.redact import redact

READ_ONLY_MODES = ("plan", "ask")
# The agent can run shell commands, so it must not inherit tokens it has no use for.
WITHHELD_ENV = ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "LLM_API_KEY", "GRAFANA_TOKEN")

Runner = Callable[[list[str], int, dict[str, str]], tuple[int, str, str]]


class CursorError(Exception):
    """The Cursor CLI could not produce an answer."""


def child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    source = os.environ if env is None else env
    return {name: value for name, value in source.items() if name not in WITHHELD_ENV}


def default_runner(argv: list[str], timeout: int, env: dict[str, str]) -> tuple[int, str, str]:
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL, check=False
        )
    except subprocess.TimeoutExpired:
        raise CursorError(f"cursor agent timed out after {timeout}s") from None
    return done.returncode, done.stdout, done.stderr


def run_agent(
    prompt: str,
    workspace: Path,
    *,
    mode: str,
    timeout: int = 300,
    binary: str | None = None,
    runner: Runner | None = None,
) -> str:
    """Send one prompt and return the answer text. The prompt is redacted before it leaves."""
    if mode not in READ_ONLY_MODES:
        raise ValueError(f"mode must be one of {READ_ONLY_MODES}, not {mode!r}")
    return _invoke(["--mode", mode], prompt, workspace, timeout=timeout, binary=binary, runner=runner)


def run_coding_agent(
    prompt: str,
    workspace: Path,
    *,
    timeout: int = 1800,
    binary: str | None = None,
    runner: Runner | None = None,
) -> str:
    """Let the agent edit files in workspace. `--force` skips per-command confirmation, so the sandbox stays on and only a harness worktree is passed."""
    return _invoke(
        ["--force", "--sandbox", "enabled"], prompt, workspace, timeout=timeout, binary=binary, runner=runner
    )


def _invoke(
    extra: list[str],
    prompt: str,
    workspace: Path,
    *,
    timeout: int,
    binary: str | None,
    runner: Runner | None,
) -> str:
    if not workspace.is_dir():
        raise CursorError(f"workspace is not a directory: {workspace}")
    exe = binary or os.environ.get("CURSOR_AGENT_BIN") or shutil.which("agent")
    if not exe:
        raise CursorError("cursor agent CLI not found; install it or set CURSOR_AGENT_BIN")
    argv = [
        exe, "-p", "--output-format", "json", "--trust",
        *extra, "--workspace", str(workspace), redact(prompt),
    ]  # fmt: skip
    code, stdout, stderr = (runner or default_runner)(argv, timeout, child_env())
    if code != 0:
        hint = " (run `agent login` or set CURSOR_API_KEY)" if "Authentication required" in stderr else ""
        raise CursorError(f"cursor agent exited {code}: {redact(stderr.strip())[:500]}{hint}")
    return _answer(stdout)


def _answer(stdout: str) -> str:
    """Read the final result object. Shape per the Cursor CLI docs: {"type":"result","is_error":false,"result":"..."}."""
    payload = None
    for chunk in (stdout.strip(), *reversed(stdout.strip().splitlines())):
        try:
            payload = json.loads(chunk)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(payload, dict):
        raise CursorError("cursor agent did not return JSON")
    if payload.get("is_error"):
        raise CursorError(f"cursor agent reported an error: {redact(str(payload.get('result', '')))[:500]}")
    text = payload.get("result")
    if not isinstance(text, str) or not text.strip():
        raise CursorError("cursor agent returned no result text")
    return text
