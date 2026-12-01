"""Reject commands that mutate a cluster, Azure, or a pull request merge."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

VALIDATION_CLUSTERS = {"beta-dev", "delta-test"}
AUTO_BRANCH = re.compile(r"^auto/ecopfm-\d+-[a-z0-9]+(?:-[a-z0-9]+)*$")
KUBECTL_READ_VERBS = {"get", "describe", "logs"}
KUBECTL_FLAGS_WITH_VALUE = {
    "-n",
    "--namespace",
    "--context",
    "--kubeconfig",
    "--cluster",
    "--user",
    "--as",
    "--as-group",
    "-o",
    "--output",
    "--request-timeout",
    "--tail",
    "--since",
    "--limit-bytes",
    "-l",
    "--selector",
    "-c",
    "--container",
}
AZ_WRITE_VERBS = {
    "create",
    "delete",
    "update",
    "set",
    "remove",
    "purge",
    "assign",
    "disable",
    "enable",
    "start",
    "stop",
    "restart",
    "scale",
    "apply",
    "patch",
    "install",
    "uninstall",
    "restore",
    "import",
    "login",
}
HELM_READ_VERBS = {"template", "get", "list", "status", "show", "search", "version", "history", "lint"}
GIT_ALLOWED = {
    "add",
    "branch",
    "checkout",
    "commit",
    "diff",
    "fetch",
    "log",
    "ls-files",
    "push",
    "remote",
    "rev-parse",
    "show",
    "status",
    "switch",
    "symbolic-ref",
    "worktree",
}
GIT_WORKTREE_VERBS = {"add", "remove", "prune", "list"}
ALLOWED_BINARIES = {"kubectl", "az", "helm", "gh", "git"}
SHELL_META = ("|", ";", "&&", "||", "$(", "`", "\n", ">")


class PolicyViolation(Exception):
    """A command is not allowed to run."""


def assert_command_allowed(command: str) -> None:
    """Raise PolicyViolation when a command can change a cluster, Azure, or merge a PR."""
    unquoted = re.sub(r"'[^']*'|\"[^\"]*\"", "", command)
    for marker in SHELL_META:
        if marker in unquoted:
            raise PolicyViolation(f"shell composition is not allowed: {command}")
    argv = shlex.split(command)
    if not argv or argv[0] not in ALLOWED_BINARIES:
        raise PolicyViolation(f"command is not allowed: {command}")
    binary = argv[0]
    if binary == "kubectl":
        _assert_kubectl(argv, command)
    elif binary == "az":
        _assert_az(argv, command)
    elif binary == "helm":
        _assert_helm(argv, command)
    elif binary == "gh":
        _assert_gh(argv, command)
    elif binary == "git":
        _assert_git(argv, command)


def _positionals(argv: list[str], flags_with_value: set[str]) -> list[str]:
    tokens: list[str] = []
    index = 1
    while index < len(argv):
        token = argv[index]
        if token in flags_with_value:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        tokens.append(token)
        index += 1
    return tokens


def _assert_kubectl(argv: list[str], command: str) -> None:
    verbs = _positionals(argv, KUBECTL_FLAGS_WITH_VALUE)
    if not verbs or verbs[0] not in KUBECTL_READ_VERBS:
        raise PolicyViolation(f"kubectl write is not allowed: {command}")


def _assert_az(argv: list[str], command: str) -> None:
    verbs = _positionals(
        argv,
        {"-n", "-g", "--name", "--resource-group", "--subscription", "-o", "--output"},
    )
    if any(token in AZ_WRITE_VERBS for token in verbs):
        raise PolicyViolation(f"azure write is not allowed: {command}")


def _assert_helm(argv: list[str], command: str) -> None:
    verbs = _positionals(argv, {"-n", "--namespace", "-f", "--values", "--set", "--kube-context"})
    if not verbs or verbs[0] not in HELM_READ_VERBS:
        raise PolicyViolation(f"helm write is not allowed: {command}")


def _assert_gh(argv: list[str], command: str) -> None:
    verbs = _positionals(
        argv,
        {"--repo", "--title", "--body", "--base", "--head", "--reviewer", "--add-reviewer"},
    )
    if len(verbs) >= 2 and verbs[0] == "pr" and verbs[1] == "merge":
        raise PolicyViolation(f"merging a pull request is not allowed: {command}")
    if len(verbs) >= 2 and verbs[0] == "pr" and verbs[1] == "review" and "--approve" in argv:
        raise PolicyViolation(f"approving a pull request is not allowed: {command}")


def _assert_git(argv: list[str], command: str) -> None:
    if any("force" in token for token in argv):
        raise PolicyViolation(f"forced git update is not allowed: {command}")
    verbs = _positionals(argv, {"-m", "--message", "-C", "-c", "-b", "-B", "--branch"})
    if not verbs or verbs[0] not in GIT_ALLOWED:
        raise PolicyViolation(f"git command is not allowed: {command}")
    if verbs[0] == "worktree" and (len(verbs) < 2 or verbs[1] not in GIT_WORKTREE_VERBS):
        raise PolicyViolation(f"git worktree command is not allowed: {command}")


def assert_validation_cluster(name: str) -> None:
    """Ticket validation runs only on beta-dev and delta-test. Never prd or an external tier."""
    if name not in VALIDATION_CLUSTERS:
        raise PolicyViolation(f"cluster is not allowed for ticket validation: {name}")


def assert_auto_branch(branch: str) -> None:
    """Agent work goes on auto/ecopfm-<id>-<slug>, never on a default or human branch."""
    if not AUTO_BRANCH.fullmatch(branch):
        raise PolicyViolation(f"branch is not an agent branch: {branch}")


def assert_inside_worktree(path: Path, worktrees_root: Path) -> None:
    """The coding agent may only work below the worktrees root, not in the operator's checkout."""
    root = worktrees_root.resolve()
    target = path.resolve()
    if target == root or root not in target.parents:
        raise PolicyViolation(f"path is outside the agent worktrees: {path}")
