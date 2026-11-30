"""Deterministic daily checklist. The LLM does not decide whether a pod is Ready."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from devops_agents.models import Finding
from devops_agents.runtime import RuntimeConfig

SYMPTOM_CHECK = {
    "PodNotReady": "pods_not_ready",
    "CrashLoopBackOff": "crashloop",
    "ImagePullBackOff": "crashloop",
    "OOMKilled": "crashloop",
    "RestartSpike": "restart_spike",
    "DeploymentRolloutStuck": "deployment_rollout",
    "WarningEvent": "warning_events",
    "GrafanaAlertFiring": "grafana_firing",
}
RESTART_SPIKE_AT = 5
WARNING_EVENT_MAX_AGE_SECONDS = 3600


@dataclass(frozen=True)
class Pod:
    name: str
    ready: bool
    phase: str
    waiting_reason: str | None = None
    terminated_reason: str | None = None
    restarts: int = 0


@dataclass(frozen=True)
class Deployment:
    name: str
    replicas: int
    ready: int
    progressing: bool | None = None


@dataclass(frozen=True)
class ClusterEvent:
    reason: str
    message: str
    type: str
    age_seconds: int | None = None
    involved: str = ""


@dataclass
class ClusterSnapshot:
    pods: list[Pod] | None = None
    deployments: list[Deployment] | None = None
    events: list[ClusterEvent] | None = None
    alerts: list[str] | None = None


@dataclass
class ChecklistReport:
    findings: list[Finding] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def classify_pod(pod: Pod) -> tuple[str, str] | None:
    if pod.terminated_reason == "OOMKilled":
        return "OOMKilled", "critical"
    if pod.waiting_reason == "CrashLoopBackOff":
        return "CrashLoopBackOff", "critical"
    if pod.waiting_reason in {"ImagePullBackOff", "ErrImagePull"}:
        return "ImagePullBackOff", "critical"
    if pod.restarts >= RESTART_SPIKE_AT:
        return "RestartSpike", "warning"
    if not pod.ready and pod.phase not in {"Succeeded", "Completed"}:
        return "PodNotReady", "warning"
    return None


def run_checklist(runtime: RuntimeConfig, snapshot: ClusterSnapshot) -> ChecklistReport:
    enabled = set(runtime.checks)
    report = ChecklistReport()
    if snapshot.pods is None:
        report.skipped.extend(
            check for check in ("pods_not_ready", "crashloop", "restart_spike") if check in enabled
        )
    else:
        for pod in snapshot.pods:
            classified = classify_pod(pod)
            if classified is None:
                continue
            symptom_id, severity = classified
            check_id = SYMPTOM_CHECK[symptom_id]
            if check_id not in enabled:
                continue
            report.findings.append(
                Finding(
                    runtime=runtime.id,
                    symptom_id=symptom_id,
                    severity=severity,
                    evidence=f"{pod.name} phase={pod.phase} waiting={pod.waiting_reason} restarts={pod.restarts}",
                    resource=pod.name,
                    check_id=check_id,
                )
            )
    if snapshot.deployments is None:
        if "deployment_rollout" in enabled:
            report.skipped.append("deployment_rollout")
    elif "deployment_rollout" in enabled:
        for deployment in snapshot.deployments:
            if deployment.replicas and deployment.ready < deployment.replicas and deployment.progressing is False:
                report.findings.append(
                    Finding(
                        runtime=runtime.id,
                        symptom_id="DeploymentRolloutStuck",
                        severity="critical",
                        evidence=(
                            f"{deployment.name} ready {deployment.ready}/{deployment.replicas} and Progressing is False"
                        ),
                        resource=deployment.name,
                        check_id="deployment_rollout",
                    )
                )
    if snapshot.events is None:
        if "warning_events" in enabled:
            report.skipped.append("warning_events")
    elif "warning_events" in enabled:
        recent = [
            event
            for event in snapshot.events
            if event.type == "Warning"
            and (event.age_seconds is None or event.age_seconds <= WARNING_EVENT_MAX_AGE_SECONDS)
        ][:10]
        if recent:
            lines = [f"{event.involved} {event.reason}: {event.message}" for event in recent]
            report.findings.append(
                Finding(
                    runtime=runtime.id,
                    symptom_id="WarningEvent",
                    severity="warning",
                    evidence="\n".join(lines),
                    resource=recent[0].involved,
                    check_id="warning_events",
                )
            )
    if snapshot.alerts is None:
        if "grafana_firing" in enabled:
            report.skipped.append("grafana_firing")
    elif "grafana_firing" in enabled and snapshot.alerts:
        report.findings.append(
            Finding(
                runtime=runtime.id,
                symptom_id="GrafanaAlertFiring",
                severity="warning",
                evidence="\n".join(snapshot.alerts),
                resource="grafana",
                check_id="grafana_firing",
            )
        )
    return report


def parse_pod_list(payload: dict) -> list[Pod]:
    pods: list[Pod] = []
    for item in payload.get("items", []):
        statuses = item.get("status", {}).get("containerStatuses") or []
        waiting = None
        terminated = None
        restarts = 0
        ready = bool(statuses)
        for status in statuses:
            restarts += int(status.get("restartCount") or 0)
            ready = ready and bool(status.get("ready"))
            waiting = ((status.get("state") or {}).get("waiting") or {}).get("reason") or waiting
            terminated = ((status.get("lastState") or {}).get("terminated") or {}).get("reason") or terminated
        pods.append(
            Pod(
                name=item.get("metadata", {}).get("name", ""),
                ready=ready,
                phase=item.get("status", {}).get("phase") or "Unknown",
                waiting_reason=waiting,
                terminated_reason=terminated,
                restarts=restarts,
            )
        )
    return pods


def parse_deployment_list(payload: dict) -> list[Deployment]:
    deployments: list[Deployment] = []
    for item in payload.get("items", []):
        progressing = None
        for condition in item.get("status", {}).get("conditions") or []:
            if condition.get("type") == "Progressing":
                progressing = condition.get("status") == "True"
        deployments.append(
            Deployment(
                name=item.get("metadata", {}).get("name", ""),
                replicas=int((item.get("spec") or {}).get("replicas") or 0),
                ready=int((item.get("status") or {}).get("readyReplicas") or 0),
                progressing=progressing,
            )
        )
    return deployments


def parse_event_list(payload: dict, now: datetime | None = None) -> list[ClusterEvent]:
    clock = now or datetime.now(timezone.utc)
    events: list[ClusterEvent] = []
    for item in payload.get("items", []):
        stamp = item.get("lastTimestamp") or item.get("eventTime")
        age = _age_seconds(stamp, clock)
        events.append(
            ClusterEvent(
                reason=item.get("reason") or "",
                message=item.get("message") or "",
                type=item.get("type") or "",
                age_seconds=age,
                involved=((item.get("involvedObject") or {}).get("name") or ""),
            )
        )
    return events


def _age_seconds(stamp: str | None, now: datetime) -> int | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0, int((now - parsed).total_seconds()))
