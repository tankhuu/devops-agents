"""Open a GitOps pull request. This module has no merge function."""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

from devops_agents.models import FileChange, PullRequest
from devops_agents.policy import PolicyViolation, assert_command_allowed
from devops_agents.runtime import RuntimeConfig
from devops_agents.vcs import current_branch, git, remote_to_slug, rev_parse

SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
RELATIVE = re.compile(r"^[A-Za-z0-9_./-]+$")
GhRunner = Callable[[list[str]], tuple[int, str, str]]


def open_pull_request(
    *,
    repo_dir: Path,
    runtime: RuntimeConfig,
    title: str,
    body: str,
    branch: str,
    changes: list[FileChange],
    wiki_page: str,
    gh: GhRunner | None = None,
    push: bool = True,
    dry_run: bool = False,
) -> PullRequest:
    if not SLUG.fullmatch(runtime.gitops_repo):
        raise PolicyViolation(f"gitops repo slug is invalid: {runtime.gitops_repo}")
    assert_origin(repo_dir, runtime.gitops_repo)
    if branch in {runtime.base_branch, "main", "master"}:
        raise PolicyViolation("refusing to commit on the default branch")
    if not changes:
        raise PolicyViolation("a pull request needs at least one file change")
    full_body = body if f"Wiki: {wiki_page}" in body else f"{body.rstrip()}\n\nWiki: {wiki_page}\n"
    if dry_run:
        return PullRequest(url="", branch=branch, body=full_body, dry_run=True)

    default = current_branch(repo_dir)
    before = rev_parse(repo_dir, "HEAD")
    git(repo_dir, "checkout", "-B", branch, default)
    try:
        for change in changes:
            write_change(repo_dir, change)
            git(repo_dir, "add", "--", change.path)
        git(repo_dir, "commit", "-m", title)
    finally:
        git(repo_dir, "checkout", default)
    if rev_parse(repo_dir, default) != before:
        raise PolicyViolation("default branch moved")

    if push and gh is None:
        git(repo_dir, "push", "-u", "origin", branch)
    runner = gh or default_gh
    create_argv = [
        "pr",
        "create",
        "--repo",
        runtime.gitops_repo,
        "--base",
        runtime.base_branch,
        "--head",
        branch,
        "--title",
        title,
        "--body",
        full_body,
    ]
    for reviewer in runtime.reviewers:
        create_argv.extend(["--reviewer", reviewer])
    url = invoke_gh(runner, create_argv).strip()
    number = url.rstrip("/").rsplit("/", 1)[-1]
    _code, checks_out, checks_err = runner(["pr", "checks", number, "--repo", runtime.gitops_repo])
    return PullRequest(
        url=url,
        branch=branch,
        body=full_body,
        checks=(checks_out or checks_err).strip(),
        dry_run=False,
    )


def assert_origin(repo_dir: Path, expected: str) -> None:
    url = git(repo_dir, "remote", "get-url", "origin").stdout.strip()
    slug = remote_to_slug(url)
    if slug != expected:
        raise PolicyViolation(f"origin {slug} is not {expected}")


def write_change(repo_dir: Path, change: FileChange) -> None:
    if change.path.startswith("/") or ".." in Path(change.path).parts or not RELATIVE.fullmatch(change.path):
        raise PolicyViolation(f"refusing path {change.path}")
    path = (repo_dir / change.path).resolve()
    root = repo_dir.resolve()
    if root not in path.parents:
        raise PolicyViolation(f"refusing path {change.path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(change.content, encoding="utf-8")


def invoke_gh(runner: GhRunner, argv: list[str]) -> str:
    assert_command_allowed(shlex.join(["gh", *argv]))
    code, stdout, stderr = runner(argv)
    if code != 0:
        raise PolicyViolation(stderr.strip() or stdout.strip() or "gh failed")
    return stdout


def default_gh(argv: list[str]) -> tuple[int, str, str]:
    assert_command_allowed(shlex.join(["gh", *argv]))
    completed = subprocess.run(["gh", *argv], check=False, capture_output=True, text=True)
    return completed.returncode, completed.stdout, completed.stderr
