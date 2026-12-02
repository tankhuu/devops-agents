"""Deterministic checks run on every coding pass before tests. The LLM never decides these."""

from __future__ import annotations

import re

from devops_agents.harness.steps import MAX_DIFF_CHARS
from devops_agents.policy import PolicyViolation, assert_auto_branch
from devops_agents.redact import _PATTERNS

# Only a value that looks like a credential: long, no spaces, brackets or markdown. Prose such as "Secret: [Add ...]" is not one.
_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|client[_-]?secret)\s*[:=]\s*[\"']?[A-Za-z0-9+/_=.-]{12,}"
)


def _looks_like_secret(line: str) -> bool:
    return (
        any(pattern.search(line) for pattern in _PATTERNS)
        or "PRIVATE KEY-----" in line
        or _CREDENTIAL_ASSIGNMENT.search(line) is not None
    )


def gate_problems(*, branch: str, diff: str) -> list[str]:
    problems: list[str] = []
    try:
        assert_auto_branch(branch)
    except PolicyViolation as exc:
        problems.append(str(exc))
    if not diff.strip():
        problems.append("the branch has no changes against the base branch")
    if len(diff) > MAX_DIFF_CHARS:
        problems.append(f"the diff is larger than {MAX_DIFF_CHARS} characters; split the ticket")
    # Only added lines matter: removing a secret is fine. Each line is checked alone: joining lines lets
    # the assignment pattern match "secret:" at the end of one line with a command on the next.
    added = [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    if any(_looks_like_secret(line) for line in added):
        problems.append("an added line looks like a secret; check the diff by hand")
    return problems
