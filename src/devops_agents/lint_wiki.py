"""Lint the compiled wiki: orphans, missing symptoms, unsourced claims, contradictions."""

from __future__ import annotations

from itertools import combinations
from pathlib import Path

from devops_agents.match import load_runbooks

PAGE_DIRS = ("runbooks", "playbooks", "services", "symptoms")
SOURCED_STATUSES = {"draft", "active"}


def lint_wiki(repo_root: Path) -> list[str]:
    wiki = repo_root / "wiki"
    errors: list[str] = []
    index_path = wiki / "index.md"
    if not index_path.is_file():
        return ["wiki/index.md is missing"]
    index = index_path.read_text(encoding="utf-8")
    if not (wiki / "log.md").is_file():
        errors.append("wiki/log.md is missing")
    for directory in PAGE_DIRS:
        folder = wiki / directory
        if not folder.is_dir():
            continue
        for page in sorted(folder.glob("*.md")):
            relative = page.relative_to(wiki).as_posix()
            if relative not in index:
                errors.append(f"orphan: {relative}")
    runbooks = load_runbooks(wiki)
    for runbook in runbooks:
        if not runbook.symptom_ids:
            errors.append(f"runbook missing symptom_ids: {runbook.path.name}")
        if runbook.status in SOURCED_STATUSES:
            if not runbook.sources:
                errors.append(f"claim without source: {runbook.path.name}")
            for source in runbook.sources:
                if not (repo_root / source).is_file():
                    errors.append(f"claim without source: {source}")
    active = [runbook for runbook in runbooks if runbook.status == "active"]
    for left, right in combinations(active, 2):
        shared = set(left.symptom_ids) & set(right.symptom_ids)
        if not shared:
            continue
        overlap = (
            "*" in left.runtimes
            or "*" in right.runtimes
            or bool(set(left.runtimes) & set(right.runtimes))
        )
        if overlap:
            symptoms = ", ".join(sorted(shared))
            errors.append(f"contradiction: {left.id} and {right.id} both active for {symptoms}")
    return errors
