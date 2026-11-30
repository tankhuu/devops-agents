"""After a human resolves an incident, propose a wiki pull request. Sources are write-once."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from devops_agents.models import Incident
from devops_agents.policy import PolicyViolation
from devops_agents.tools.gitops_pr import GhRunner, invoke_gh
from devops_agents.vcs import current_branch, git, origin_slug, rev_parse


class ImmutableSourceError(Exception):
    """A file under sources/ already exists and cannot be edited."""


@dataclass(frozen=True)
class WikiProposal:
    branch: str
    pr_url: str
    source_path: str
    runbook_path: str
    dry_run: bool = False


def propose_wiki_update(
    *,
    repo_root: Path,
    incident: Incident,
    resolution: str,
    symptom_id: str,
    day: date,
    gh: GhRunner | None = None,
    push: bool = True,
    dry_run: bool = False,
) -> WikiProposal:
    if incident.state != "resolved":
        raise ValueError(f"incident {incident.id} is {incident.state}, not resolved")
    source_rel = f"sources/incidents/{incident.id}.md"
    if source_tracked(repo_root, source_rel):
        raise ImmutableSourceError(source_rel)
    runbook_id = _runbook_id(symptom_id, incident.runtime)
    runbook_rel = f"wiki/runbooks/{runbook_id}.md"
    branch = f"wiki/{incident.id}"
    if dry_run:
        return WikiProposal("", "", source_rel, runbook_rel, dry_run=True)

    slug = origin_slug(repo_root)
    default = current_branch(repo_root)
    before = rev_parse(repo_root, "HEAD")
    git(repo_root, "checkout", "-B", branch, default)
    try:
        _write(repo_root, source_rel, _source_text(incident, resolution, symptom_id, day))
        _write(repo_root, runbook_rel, _runbook_text(runbook_id, symptom_id, incident, source_rel, resolution))
        _update_index(repo_root, runbook_id, runbook_rel, symptom_id)
        _update_log(repo_root, day, incident.id, runbook_id)
        git(repo_root, "add", "--", source_rel, runbook_rel, "wiki/index.md", "wiki/log.md")
        git(repo_root, "commit", "-m", f"Add runbook draft for {incident.id}")
    finally:
        git(repo_root, "checkout", default)
    if rev_parse(repo_root, default) != before:
        raise PolicyViolation("default branch moved")
    if push and gh is None:
        git(repo_root, "push", "-u", "origin", branch)
    title = f"Wiki: draft runbook for {symptom_id}"
    body = (
        f"Incident `{incident.id}` was resolved.\n\n"
        f"Source: {source_rel}\n\n"
        f"Wiki: {runbook_rel}\n"
    )
    runner = gh
    if runner is None:
        from devops_agents.tools.gitops_pr import default_gh

        runner = default_gh
    url = invoke_gh(
        runner,
        [
            "pr",
            "create",
            "--repo",
            slug,
            "--base",
            default,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ],
    ).strip()
    return WikiProposal(branch=branch, pr_url=url, source_path=source_rel, runbook_path=runbook_rel)


def source_tracked(repo_root: Path, relative: str) -> bool:
    if (repo_root / relative).is_file():
        return True
    log = git(repo_root, "log", "--all", "--oneline", "--", relative, check=False)
    return bool(log.stdout.strip())


def _runbook_id(symptom_id: str, runtime_id: str) -> str:
    raw = f"{symptom_id}-{runtime_id}".lower()
    return "".join(char if char.isalnum() or char == "-" else "-" for char in raw)


def _write(repo_root: Path, relative: str, content: str) -> None:
    if relative.startswith("sources/") and source_tracked(repo_root, relative):
        raise ImmutableSourceError(relative)
    path = repo_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _source_text(incident: Incident, resolution: str, symptom_id: str, day: date) -> str:
    evidence = "\n".join(f"- {finding.evidence}" for finding in incident.findings)
    return (
        f"---\n"
        f"id: {incident.id}\n"
        f"runtime: {incident.runtime}\n"
        f"symptom_id: {symptom_id}\n"
        f"date: {day.isoformat()}\n"
        f"---\n\n"
        f"# {incident.id}\n\n"
        f"## Evidence\n\n{evidence}\n\n"
        f"## Resolution\n\n{resolution.strip()}\n"
    )


def _runbook_text(
    runbook_id: str,
    symptom_id: str,
    incident: Incident,
    source_rel: str,
    resolution: str,
) -> str:
    return (
        f"---\n"
        f"id: {runbook_id}\n"
        f"symptom_ids:\n"
        f"  - {symptom_id}\n"
        f"runtimes:\n"
        f"  - {incident.runtime}\n"
        f"risk: pr\n"
        f"status: draft\n"
        f"sources:\n"
        f"  - {source_rel}\n"
        f"---\n\n"
        f"# {symptom_id} on {incident.runtime}\n\n"
        f"## Khi nào dùng\n\n"
        f"Symptom `{symptom_id}` trên `{incident.runtime}`.\n\n"
        f"## Các bước\n\n"
        f"Mở pull request GitOps. Không merge tự động.\n\n"
        f"## Kết quả lần trước\n\n"
        f"{resolution.strip()}\n"
    )


def _update_index(repo_root: Path, runbook_id: str, runbook_rel: str, symptom_id: str) -> None:
    path = repo_root / "wiki" / "index.md"
    text = path.read_text(encoding="utf-8")
    relative = runbook_rel.removeprefix("wiki/")
    link = f"- [{runbook_id}]({relative}) — Draft cho {symptom_id}."
    if relative in text:
        return
    header = "## Runbooks\n"
    if header not in text:
        text = text.rstrip() + f"\n\n{header}\n{link}\n"
    else:
        at = text.find(header) + len(header)
        text = text[:at] + link + "\n" + text[at:]
    path.write_text(text, encoding="utf-8")


def _update_log(repo_root: Path, day: date, incident_id: str, runbook_id: str) -> None:
    path = repo_root / "wiki" / "log.md"
    line = f"- {day.isoformat()} — Ingest {incident_id}. Draft runbook `{runbook_id}`.\n"
    existing = path.read_text(encoding="utf-8") if path.is_file() else "# Log\n\n"
    if line not in existing:
        path.write_text(existing.rstrip() + "\n" + line, encoding="utf-8")
