"""Detached git worktrees of a target repo at origin/<base>. The operator's own checkout is never touched."""

from __future__ import annotations

import shutil
from pathlib import Path

from devops_agents.policy import PolicyViolation, assert_inside_worktree
from devops_agents.ticket_models import RepoTarget
from devops_agents.vcs import CommandError, git, origin_slug

WORKTREES = ".worktrees"


def worktree_path(root: Path, target: RepoTarget, ticket_key: str) -> Path:
    path = root / WORKTREES / ticket_key / target.name
    assert_inside_worktree(path, root / WORKTREES)
    return path


def prepare_worktree(root: Path, target: RepoTarget, ticket_key: str, *, fetch: bool = True) -> Path:
    """Check out origin/<base> detached under <root>/.worktrees/<key>/<repo>, replacing any older copy."""
    repo = Path(target.local_path)
    if not (repo / ".git").exists():
        raise PolicyViolation(f"{target.name} is not a git checkout: {repo}")
    if origin_slug(repo) != target.slug:
        raise PolicyViolation(f"origin of {repo} is not {target.slug}")
    path = worktree_path(root, target, ticket_key)
    if fetch:
        git(repo, "fetch", "origin", target.base_branch)
    ref = f"origin/{target.base_branch}"
    git(repo, "rev-parse", "--verify", ref)
    if path.exists():
        remove_worktree(target, path)
    git(repo, "worktree", "prune")
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "--detach", str(path), ref)
    return path


def remove_worktree(target: RepoTarget, path: Path) -> None:
    """Remove a harness worktree. An agent can leave untracked files, which `git worktree remove` refuses.
    `--force` is blocked by policy, so then the directory is deleted and the registration pruned. Callers pass
    only paths from worktree_path(), which is already checked to be under .worktrees/."""
    repo = Path(target.local_path)
    try:
        git(repo, "worktree", "remove", str(path))
    except CommandError:
        shutil.rmtree(path)
        git(repo, "worktree", "prune")
