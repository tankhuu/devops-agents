"""Read-only Kubernetes access for one runtime. Commands are argv lists, never a shell."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from devops_agents.checklist import (
    ClusterSnapshot,
    parse_deployment_list,
    parse_event_list,
    parse_pod_list,
)
from devops_agents.policy import assert_command_allowed
from devops_agents.runtime import RuntimeConfig
from devops_agents.tools.k8s_read import build_argv


def kubeconfig_path(runtime: RuntimeConfig) -> Path:
    return Path.home() / ".kube" / runtime.installation / runtime.environment


def ensure_kubeconfig(runtime: RuntimeConfig) -> Path | None:
    path = kubeconfig_path(runtime)
    if path.is_file():
        return path
    if os.environ.get("DEVOPS_AGENTS_FETCH_KUBECONFIG") != "1":
        return None
    script = Path.home() / "skills" / "scripts" / "get_k8s_credential.sh"
    if not script.is_file():
        return None
    subprocess.run(
        ["bash", str(script), runtime.installation, runtime.environment],
        check=False,
        capture_output=True,
        text=True,
    )
    return path if path.is_file() else None


def load_snapshot(runtime: RuntimeConfig, alerts: list[str] | None) -> ClusterSnapshot:
    config = ensure_kubeconfig(runtime)
    if config is None:
        return ClusterSnapshot(pods=None, deployments=None, events=None, alerts=alerts)
    try:
        pods = parse_pod_list(_kubectl_json(runtime, config, "get", "pods"))
        deployments = parse_deployment_list(_kubectl_json(runtime, config, "get", "deployments"))
        events = parse_event_list(_kubectl_json(runtime, config, "get", "events"))
    except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return ClusterSnapshot(pods=None, deployments=None, events=None, alerts=alerts)
    return ClusterSnapshot(pods=pods, deployments=deployments, events=events, alerts=alerts)


def _kubectl_json(runtime: RuntimeConfig, kubeconfig: Path, verb: str, kind: str) -> dict:
    argv = build_argv(verb=verb, kind=kind, name=None, namespace=runtime.namespace, output="json")
    assert_command_allowed(" ".join(argv))
    completed = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "KUBECONFIG": str(kubeconfig)},
        timeout=15,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"kubectl failed for {kind}")
    return json.loads(completed.stdout or "{}")
