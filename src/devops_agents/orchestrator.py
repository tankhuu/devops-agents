"""Deterministic state machine. OpenHands is used only for the fuzzy steps."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from devops_agents.checklist import ChecklistReport, ClusterSnapshot, run_checklist
from devops_agents.match import load_runbooks, match_runbook
from devops_agents.models import Decision, FileChange, Finding, Incident, is_actionable
from devops_agents.runtime import RuntimeConfig
from devops_agents.store import save_incident
from devops_agents.tools.gitops_pr import GhRunner, open_pull_request
from devops_agents.tools.github_issue import open_issue

Decider = Callable[[Finding], Decision]


@dataclass
class Observation:
    report: ChecklistReport
    incidents: list[Incident]


def no_safe_diff(finding: Finding) -> Decision:
    return Decision(summary=finding.evidence, changes=(), safe=False)


def observe(
    *,
    repo_root: Path,
    runtime: RuntimeConfig,
    snapshot: ClusterSnapshot,
    day: date,
    gh: GhRunner | None = None,
    push: bool = False,
    dry_run: bool = True,
    decider: Decider | None = None,
) -> Observation:
    if not runtime.enabled:
        raise ValueError(f"{runtime.id} is disabled")
    report = run_checklist(runtime, snapshot)
    actionable = [finding for finding in report.findings if is_actionable(finding.severity)]
    if not actionable:
        return Observation(report=report, incidents=[])
    _write_health(repo_root, runtime.id, day, actionable)
    incidents = [
        handle_finding(
            repo_root=repo_root,
            runtime=runtime,
            finding=finding,
            day=day,
            gh=gh,
            push=push,
            dry_run=dry_run,
            decider=decider or no_safe_diff,
        )
        for finding in actionable
    ]
    return Observation(report=report, incidents=incidents)


def handle_finding(
    *,
    repo_root: Path,
    runtime: RuntimeConfig,
    finding: Finding,
    day: date,
    gh: GhRunner | None = None,
    push: bool = False,
    dry_run: bool = True,
    decider: Decider | None = None,
) -> Incident:
    incident = Incident(
        id=_incident_id(finding, day),
        runtime=runtime.id,
        state="observed",
        findings=[finding],
        dry_run=dry_run,
    )
    runbook = match_runbook(finding, load_runbooks(repo_root / "wiki"))
    if runbook is not None:
        incident.transition("matched")
        incident.runbook_id = runbook.id
        if runbook.status == "active" and runbook.risk == "pr" and runbook.gitops:
            changes = [
                FileChange(path=str(item["path"]), content=str(item["content"]))
                for item in runbook.gitops
            ]
            wiki_page = runbook.path.relative_to(repo_root).as_posix()
            pr = open_pull_request(
                repo_dir=_gitops_dir(repo_root, runtime),
                runtime=runtime,
                title=f"Remediate {finding.symptom_id} on {runtime.id}",
                body=f"Runbook `{runbook.id}` matched `{finding.symptom_id}`.\n\n{finding.evidence}",
                branch=f"devops-agents/{incident.id}",
                changes=changes,
                wiki_page=wiki_page,
                gh=gh,
                push=push,
                dry_run=dry_run,
            )
            if not pr.dry_run:
                incident.transition("awaiting_human")
                incident.pr_url = pr.url
    else:
        incident.transition("unknown")
        decision = (decider or no_safe_diff)(finding)
        if decision.safe and decision.changes:
            pr = open_pull_request(
                repo_dir=_gitops_dir(repo_root, runtime),
                runtime=runtime,
                title=f"Propose fix for {finding.symptom_id} on {runtime.id}",
                body=decision.summary,
                branch=f"devops-agents/{incident.id}",
                changes=list(decision.changes),
                wiki_page="wiki/index.md",
                gh=gh,
                push=push,
                dry_run=dry_run,
            )
            if not pr.dry_run:
                incident.transition("awaiting_human")
                incident.pr_url = pr.url
        else:
            issue = open_issue(
                repo=runtime.issue_repo,
                title=f"Investigate {finding.symptom_id} on {runtime.id}",
                body=_issue_body(finding, decision.summary),
                gh=gh,
                dry_run=dry_run,
            )
            if not issue.dry_run:
                incident.transition("issue_opened")
                incident.issue_url = issue.url
    save_incident(repo_root, incident)
    return incident


def mark_resolved(incident: Incident) -> Incident:
    if incident.state == "resolved":
        return incident
    if incident.state == "matched":
        incident.transition("resolved")
        return incident
    incident.transition("resolved")
    return incident


def _gitops_dir(repo_root: Path, runtime: RuntimeConfig) -> Path:
    override = repo_root / ".gitops" / runtime.id
    if (override / ".git").is_dir():
        return override
    return repo_root


def _incident_id(finding: Finding, day: date) -> str:
    digest = hashlib.sha256(finding.evidence.encode("utf-8")).hexdigest()[:8]
    return f"inc-{day.strftime('%Y%m%d')}-{finding.runtime}-{finding.symptom_id}-{digest}"


def _issue_body(finding: Finding, summary: str) -> str:
    return (
        f"No stored runbook matched `{finding.symptom_id}`.\n\n"
        f"Evidence:\n\n{finding.evidence}\n\n"
        f"Investigation:\n\n{summary}\n\n"
        "No safe GitOps diff was proposed. A person needs to review this before any change.\n"
    )


def _write_health(repo_root: Path, runtime_id: str, day: date, findings: list[Finding]) -> None:
    path = repo_root / "sources" / "health" / f"{day.isoformat()}-{runtime_id}.md"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Health {day.isoformat()} {runtime_id}", ""]
    for finding in findings:
        lines.append(f"- {finding.severity} `{finding.symptom_id}` {finding.resource}: {finding.evidence}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
