"""Shared records for checks, incidents, and pull requests."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


SEVERITY_RANK = {"ok": 0, "warning": 1, "critical": 2}

INCIDENT_EDGES: dict[str, set[str]] = {
    "observed": {"matched", "unknown"},
    "matched": {"awaiting_human", "resolved"},
    "unknown": {"awaiting_human", "issue_opened"},
    "awaiting_human": {"resolved"},
    "issue_opened": {"resolved"},
    "resolved": {"wiki_proposed"},
}


def is_actionable(severity: str) -> bool:
    return SEVERITY_RANK[severity] >= SEVERITY_RANK["warning"]


@dataclass(frozen=True)
class Finding:
    runtime: str
    symptom_id: str
    severity: str
    evidence: str
    resource: str = ""
    check_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Finding:
        return cls(
            runtime=payload["runtime"],
            symptom_id=payload["symptom_id"],
            severity=payload["severity"],
            evidence=payload["evidence"],
            resource=payload.get("resource", ""),
            check_id=payload.get("check_id", ""),
        )


@dataclass
class Incident:
    id: str
    runtime: str
    state: str
    findings: list[Finding] = field(default_factory=list)
    runbook_id: str | None = None
    pr_url: str | None = None
    issue_url: str | None = None
    wiki_pr_url: str | None = None
    dry_run: bool = False

    def transition(self, new_state: str) -> None:
        allowed = INCIDENT_EDGES.get(self.state, set())
        if new_state not in allowed:
            raise ValueError(f"cannot move incident from {self.state} to {new_state}")
        self.state = new_state

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["findings"] = [finding.to_dict() for finding in self.findings]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Incident:
        findings = [Finding.from_dict(item) for item in payload.get("findings", [])]
        return cls(
            id=payload["id"],
            runtime=payload["runtime"],
            state=payload["state"],
            findings=findings,
            runbook_id=payload.get("runbook_id"),
            pr_url=payload.get("pr_url"),
            issue_url=payload.get("issue_url"),
            wiki_pr_url=payload.get("wiki_pr_url"),
            dry_run=bool(payload.get("dry_run", False)),
        )


@dataclass(frozen=True)
class FileChange:
    path: str
    content: str


@dataclass(frozen=True)
class PullRequest:
    url: str
    branch: str
    body: str
    checks: str = ""
    dry_run: bool = False


@dataclass(frozen=True)
class Issue:
    url: str
    title: str
    body: str
    dry_run: bool = False


@dataclass(frozen=True)
class Decision:
    """Result of an investigation. A diff is applied only when safe is true."""

    summary: str
    changes: tuple[FileChange, ...] = ()
    safe: bool = False
