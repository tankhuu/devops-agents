"""Git helpers that do not change the operator's git config."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

from devops_agents.policy import assert_command_allowed


class CommandError(Exception):
    def __init__(self, argv: list[str], returncode: int, stderr: str):
        super().__init__(f"{' '.join(argv)} failed ({returncode}): {stderr}")
        self.argv = argv
        self.returncode = returncode
        self.stderr = stderr


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run git inside repo. Identity is passed per invocation, not written to config."""
    assert_command_allowed(shlex.join(["git", *args]))
    argv = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.email=devops-agents@localhost",
        "-c",
        "user.name=devops-agents",
        *args,
    ]
    completed = subprocess.run(argv, check=False, capture_output=True, text=True)
    if check and completed.returncode != 0:
        raise CommandError(argv, completed.returncode, completed.stderr.strip())
    return completed


def rev_parse(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def current_branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def origin_slug(repo: Path) -> str:
    url = git(repo, "remote", "get-url", "origin").stdout.strip()
    return remote_to_slug(url)


def remote_to_slug(url: str) -> str:
    cleaned = url.strip()
    if cleaned.endswith(".git"):
        cleaned = cleaned[: -len(".git")]
    # also SSH host aliases such as git@github.com-tankhuu:owner/repo
    alias = re.match(r"^git@github\.com(?:-[\w.-]+)?:(.+)$", cleaned)
    if alias:
        return alias.group(1)
    marker = "github.com/"
    if marker in cleaned:
        return cleaned.split(marker, 1)[1]
    return cleaned
