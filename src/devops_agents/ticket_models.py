"""Records and state machine for one Jira ticket run. The LLM never moves a state; the orchestrator does."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

# Names as seen on backbase.atlassian.net ("Sub-Task", "Tech Story"); matching ignores case.
ALLOWED_ISSUE_TYPES = ("Story", "Tech Story", "Task", "Sub-Task")

TICKET_EDGES: dict[str, set[str]] = {
    "discovered": {"planning"},
    "planning": {"planned", "failed"},
    "planned": {"coding", "awaiting_approval"},
    "coding": {"testing", "escalated"},
    "testing": {"reviewing", "coding", "escalated"},
    "reviewing": {"pr_opened", "coding", "escalated"},
    "pr_opened": {"awaiting_approval"},
    "awaiting_approval": {"coding", "rejected", "validating"},
    "validating": {"validated", "validation_failed"},
    "validated": {"summarizing"},
    "validation_failed": {"summarizing"},
    "failed": {"summarizing"},
    "escalated": {"summarizing"},
    "rejected": {"summarizing"},
    "summarizing": {"wiki_proposed"},
    "wiki_proposed": set(),
}
TERMINAL_STATE = "wiki_proposed"
RETRY_FROM = {"testing", "reviewing"}

APPROVED_CLUSTERS = {
    "approved_all": ("beta-dev", "delta-test"),
    "approved_beta_dev": ("beta-dev",),
    "approved_delta_test": ("delta-test",),
}


def canonical_issue_type(name: str) -> str:
    for allowed in ALLOWED_ISSUE_TYPES:
        if allowed.lower() == name.lower():
            return allowed
    raise ValueError(f"issue type {name!r} is not handled (Epics are excluded)")


@dataclass(frozen=True)
class JiraTicket:
    key: str
    issue_type: str
    summary: str
    description: str
    status: str
    updated_at: str
    priority: str = ""
    labels: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    parent_key: str | None = None
    remote_links: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        try:
            canonical = canonical_issue_type(self.issue_type)
        except ValueError as exc:
            raise ValueError(f"{self.key}: {exc}") from exc
        object.__setattr__(self, "issue_type", canonical)


@dataclass(frozen=True)
class RepoTarget:
    name: str
    slug: str
    local_path: str
    base_branch: str = "main"
    keywords: tuple[str, ...] = ()
    test_commands: tuple[tuple[str, ...], ...] = ()
    cluster_relevant: bool = False


@dataclass(frozen=True)
class PlanStep:
    description: str
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutionPlan:
    ticket_key: str
    requires_code_change: bool
    targets: tuple[str, ...]
    steps: tuple[PlanStep, ...]
    acceptance_checks: tuple[str, ...] = ()
    validation_clusters: tuple[str, ...] = ()
    risk_level: str = "medium"
    assumptions_and_gaps: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewFinding:
    severity: str
    blocking: bool
    file: str
    message: str
    line: int | None = None
    suggested_fix: str = ""


@dataclass(frozen=True)
class ReviewReport:
    findings: tuple[ReviewFinding, ...]
    summary: str = ""

    @property
    def passed(self) -> bool:
        return not any(finding.blocking for finding in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "passed": self.passed}


@dataclass(frozen=True)
class ClusterValidationResult:
    cluster: str
    mode: str
    kubeconfig_ok: bool
    health_findings: int
    test_suite_executed: bool
    test_suite_passed: bool | None = None
    summary: str = ""


@dataclass(frozen=True)
class ValidationReport:
    run_id: str
    clusters: tuple[ClusterValidationResult, ...]

    @property
    def overall_passed(self) -> bool:
        return bool(self.clusters) and all(
            item.kubeconfig_ok and item.health_findings == 0 and item.test_suite_passed is not False
            for item in self.clusters
        )

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "overall_passed": self.overall_passed}


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    decision: str
    approved_by: str
    approved_at: str
    pr_head_sha: str
    slack_channel: str = ""
    slack_thread_ts: str = ""
    feedback: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_approval_id(ticket_key: str, run_id: str, head_sha: str) -> str:
    """An approval is only valid for the exact commit it was given for."""
    digest = hashlib.sha256(f"{ticket_key}:{run_id}:{head_sha}".encode("utf-8")).hexdigest()
    return digest[:16]


def new_run_id(now: datetime | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(3)}"


@dataclass
class TicketWorkItem:
    ticket_key: str
    run_id: str
    ticket_updated_at: str
    state: str = "discovered"
    iteration: int = 0
    max_iterations: int = 3
    head_sha: str | None = None
    pr_urls: list[str] = field(default_factory=list)
    approval: ApprovalRecord | None = None
    wiki_pr_url: str | None = None
    dry_run: bool = True

    def transition(self, new_state: str) -> None:
        if new_state not in TICKET_EDGES.get(self.state, set()):
            raise ValueError(f"cannot move {self.ticket_key} from {self.state} to {new_state}")
        if new_state == "coding":
            self._enter_coding()
        if new_state == "validating" and (self.approval is None or self.approval.decision not in APPROVED_CLUSTERS):
            raise ValueError(f"{self.ticket_key} has no approval to validate")
        self.state = new_state

    def _enter_coding(self) -> None:
        if self.state in RETRY_FROM:
            if self.iteration >= self.max_iterations:
                raise ValueError(f"{self.ticket_key} used all {self.max_iterations} coding passes")
            self.iteration += 1
        else:
            # first pass, or a new round after "Request Revisions"
            self.iteration = 1
            self.approval = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["approval"] = self.approval.to_dict() if self.approval else None
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> TicketWorkItem:
        data = dict(payload)
        approval = data.pop("approval", None)
        return cls(approval=ApprovalRecord(**approval) if approval else None, **data)


def should_skip(existing: TicketWorkItem | None, ticket: JiraTicket) -> bool:
    """Skip a ticket whose run is still open, or whose finished run saw the same Jira update."""
    if existing is None:
        return False
    if existing.state != TERMINAL_STATE:
        return True
    return existing.ticket_updated_at == ticket.updated_at


def approved_clusters(
    item: TicketWorkItem,
    current_head_sha: str,
    allowed_users: tuple[str, ...],
) -> tuple[str, ...]:
    """Clusters the approval covers. Raises unless the approval is from an allowed user for this exact commit."""
    approval = item.approval
    if approval is None:
        raise ValueError(f"{item.ticket_key} has no approval")
    if approval.approved_by not in allowed_users:
        raise ValueError(f"{approval.approved_by} may not approve")
    if approval.pr_head_sha != current_head_sha:
        raise ValueError("approval was given for a different commit")
    if approval.approval_id != make_approval_id(item.ticket_key, item.run_id, current_head_sha):
        raise ValueError("approval id does not match this run")
    clusters = APPROVED_CLUSTERS.get(approval.decision)
    if clusters is None:
        raise ValueError(f"decision {approval.decision!r} does not approve validation")
    return clusters
