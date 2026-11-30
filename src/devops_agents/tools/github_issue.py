"""Open a GitHub issue when an investigation has no safe diff. Never merges."""

from __future__ import annotations

import shlex

from devops_agents.models import Issue
from devops_agents.policy import PolicyViolation, assert_command_allowed
from devops_agents.tools.gitops_pr import SLUG, GhRunner, default_gh


def open_issue(
    *,
    repo: str,
    title: str,
    body: str,
    gh: GhRunner | None = None,
    dry_run: bool = False,
) -> Issue:
    if not SLUG.fullmatch(repo):
        raise PolicyViolation(f"issue repo slug is invalid: {repo}")
    if dry_run:
        return Issue(url="", title=title, body=body, dry_run=True)
    argv = ["issue", "create", "--repo", repo, "--title", title, "--body", body]
    assert_command_allowed(shlex.join(["gh", *argv]))
    code, stdout, stderr = (gh or default_gh)(argv)
    if code != 0:
        raise PolicyViolation(stderr.strip() or stdout.strip() or "gh issue create failed")
    return Issue(url=stdout.strip(), title=title, body=body)
