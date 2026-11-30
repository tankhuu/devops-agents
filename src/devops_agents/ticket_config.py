"""Load config/jira.yaml, config/repos.yaml, config/slack.yaml and map a ticket to repositories."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from devops_agents.paths import find_repo_root
from devops_agents.ticket_models import ALLOWED_ISSUE_TYPES, JiraTicket, RepoTarget

GITHUB_URL = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?=[/\s)#?]|$)")
LINK_SCORE = 100


@dataclass(frozen=True)
class JiraConfig:
    project: str
    issue_types: tuple[str, ...]
    done_statuses: tuple[str, ...]


@dataclass(frozen=True)
class SlackConfig:
    channel_id: str
    allowed_approver_user_ids: tuple[str, ...]

    def is_authorized(self, user_id: str) -> bool:
        """An empty allow-list approves nobody."""
        return user_id in self.allowed_approver_user_ids


def _read(name: str, root: Path | None) -> dict:
    path = (root or find_repo_root()) / "config" / name
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_jira_config(root: Path | None = None) -> JiraConfig:
    payload = _read("jira.yaml", root)
    issue_types = tuple(payload["issue_types"])
    unknown = [item for item in issue_types if item not in ALLOWED_ISSUE_TYPES]
    if unknown:
        raise ValueError(f"jira.yaml has issue types that are not handled: {', '.join(unknown)}")
    return JiraConfig(
        project=str(payload["project"]),
        issue_types=issue_types,
        done_statuses=tuple(payload.get("done_statuses") or ()),
    )


def build_jql(config: JiraConfig) -> str:
    types = ", ".join(f'"{item}"' for item in config.issue_types)
    clauses = [f"project = {config.project}", "assignee = currentUser()", f"issuetype IN ({types})"]
    if config.done_statuses:
        statuses = ", ".join(f'"{item}"' for item in config.done_statuses)
        clauses.append(f"status NOT IN ({statuses})")
    return " AND ".join(clauses) + " ORDER BY priority DESC, updated DESC"


def load_slack_config(root: Path | None = None) -> SlackConfig:
    payload = _read("slack.yaml", root)
    return SlackConfig(
        channel_id=str(payload.get("channel_id") or ""),
        allowed_approver_user_ids=tuple(str(item) for item in (payload.get("allowed_approver_user_ids") or ())),
    )


def load_repos(root: Path | None = None) -> list[RepoTarget]:
    payload = _read("repos.yaml", root)
    repos: list[RepoTarget] = []
    for item in payload.get("repos", []):
        repos.append(
            RepoTarget(
                name=str(item["name"]),
                slug=str(item["slug"]),
                local_path=os.path.expanduser(str(item["local_path"])),
                base_branch=str(item.get("base_branch") or "main"),
                keywords=tuple(str(word).lower() for word in (item.get("keywords") or ())),
                test_commands=tuple(tuple(str(arg) for arg in command) for command in (item.get("test_commands") or ())),
                cluster_relevant=bool(item.get("cluster_relevant", False)),
            )
        )
    names = [repo.name for repo in repos]
    if len(names) != len(set(names)):
        raise ValueError("duplicate repo name in repos.yaml")
    return repos


def _text(ticket: JiraTicket) -> str:
    parts = [ticket.summary, ticket.description, *ticket.labels, *ticket.components, *ticket.remote_links]
    return "\n".join(parts).lower()


def rank_repos(ticket: JiraTicket, repos: list[RepoTarget]) -> list[tuple[RepoTarget, int]]:
    """Repos that the ticket mentions, best first. A linked GitHub repo outranks any keyword."""
    text = _text(ticket)
    linked = {match.group(1).lower() for match in GITHUB_URL.finditer(text)}
    ranked: list[tuple[RepoTarget, int]] = []
    for repo in repos:
        score = LINK_SCORE if repo.slug.lower() in linked else 0
        for word in repo.keywords:
            if re.search(rf"(?<![a-z0-9-]){re.escape(word)}(?![a-z0-9-])", text):
                score += 1
        if score:
            ranked.append((repo, score))
    return sorted(ranked, key=lambda pair: (-pair[1], pair[0].name))


def pick_repo(ticket: JiraTicket, repos: list[RepoTarget]) -> RepoTarget | None:
    """The one repo the ticket points at. None when nothing matches or two repos tie: ask a person."""
    ranked = rank_repos(ticket, repos)
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]
