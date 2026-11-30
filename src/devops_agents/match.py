"""Match a finding to a runbook by symptom id. Fuzzy text matches are not used."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from devops_agents.models import Finding


@dataclass(frozen=True)
class Runbook:
    id: str
    path: Path
    symptom_ids: tuple[str, ...]
    runtimes: tuple[str, ...]
    status: str
    risk: str
    sources: tuple[str, ...]
    gitops: tuple[dict[str, str], ...]
    body: str


def load_runbooks(wiki_dir: Path) -> list[Runbook]:
    directory = wiki_dir / "runbooks"
    if not directory.is_dir():
        return []
    return [parse_runbook(path) for path in sorted(directory.glob("*.md"))]


def parse_runbook(path: Path) -> Runbook:
    frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
    symptom_ids = tuple(frontmatter.get("symptom_ids") or ())
    gitops = tuple(frontmatter.get("gitops") or ())
    return Runbook(
        id=str(frontmatter.get("id") or path.stem),
        path=path,
        symptom_ids=tuple(str(item) for item in symptom_ids),
        runtimes=tuple(str(item) for item in (frontmatter.get("runtimes") or ())),
        status=str(frontmatter.get("status") or "draft"),
        risk=str(frontmatter.get("risk") or "pr"),
        sources=tuple(str(item) for item in (frontmatter.get("sources") or ())),
        gitops=gitops,
        body=body,
    )


def split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    raw = text[4:end]
    body = text[end + 4 :]
    if body.startswith("\n"):
        body = body[1:]
    payload = yaml.safe_load(raw) or {}
    if not isinstance(payload, dict):
        raise ValueError("runbook frontmatter must be a mapping")
    return payload, body


def match_runbook(finding: Finding, runbooks: list[Runbook]) -> Runbook | None:
    hits = [
        runbook
        for runbook in runbooks
        if finding.symptom_id in runbook.symptom_ids and _runtime_matches(runbook, finding.runtime)
    ]
    active = [runbook for runbook in hits if runbook.status == "active"]
    if active:
        return active[0]
    return hits[0] if hits else None


def _runtime_matches(runbook: Runbook, runtime_id: str) -> bool:
    return "*" in runbook.runtimes or runtime_id in runbook.runtimes
