"""Load per-runtime configuration. Disabled runtimes stay in the registry and do not run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from devops_agents.paths import find_repo_root


@dataclass(frozen=True)
class RuntimeConfig:
    id: str
    installation: str
    environment: str
    enabled: bool
    namespace: str
    gitops_repo: str
    issue_repo: str
    grafana_url: str
    reviewers: tuple[str, ...]
    checks: tuple[str, ...]
    base_branch: str = "main"

    @property
    def slug(self) -> str:
        return f"{self.installation}-{self.environment}"


@dataclass(frozen=True)
class CheckCatalog:
    ids: tuple[str, ...]


def runtime_dir(root: Path | None = None) -> Path:
    return (root or find_repo_root()) / "runtimes"


def load_catalog(root: Path | None = None) -> CheckCatalog:
    path = (root or find_repo_root()) / "checklists" / "daily.yaml"
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ids = tuple(item["id"] for item in payload.get("checks", []))
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate check id in {path}")
    return CheckCatalog(ids=ids)


def load_runtimes(root: Path | None = None) -> list[RuntimeConfig]:
    base = root or find_repo_root()
    catalog = load_catalog(base)
    configs: list[RuntimeConfig] = []
    for path in sorted((base / "runtimes").glob("*.yaml")):
        if path.name.startswith("_") or path.name.startswith("."):
            continue
        configs.append(_parse_runtime(path, catalog))
    return configs


def enabled_runtimes(root: Path | None = None) -> list[RuntimeConfig]:
    return [runtime for runtime in load_runtimes(root) if runtime.enabled]


def get_runtime(runtime_id: str, root: Path | None = None) -> RuntimeConfig:
    for runtime in load_runtimes(root):
        if runtime.id == runtime_id:
            return runtime
    raise KeyError(f"unknown runtime: {runtime_id}")


def _parse_runtime(path: Path, catalog: CheckCatalog) -> RuntimeConfig:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    required = ("id", "installation", "environment", "gitops_repo", "grafana_url", "checks")
    missing = [key for key in required if key not in payload]
    if missing:
        raise ValueError(f"{path.name} missing {', '.join(missing)}")
    checks = tuple(payload["checks"])
    unknown = [check for check in checks if check not in catalog.ids]
    if unknown:
        raise ValueError(f"{path.name} has unknown checks: {', '.join(unknown)}")
    reviewers = tuple(payload.get("reviewers") or ())
    return RuntimeConfig(
        id=str(payload["id"]),
        installation=str(payload["installation"]),
        environment=str(payload["environment"]),
        enabled=bool(payload.get("enabled", False)),
        namespace=str(payload.get("namespace") or "backbase"),
        gitops_repo=str(payload["gitops_repo"]),
        issue_repo=str(payload.get("issue_repo") or payload["gitops_repo"]),
        grafana_url=str(payload["grafana_url"]),
        reviewers=reviewers,
        checks=checks,
        base_branch=str(payload.get("base_branch") or "main"),
    )
