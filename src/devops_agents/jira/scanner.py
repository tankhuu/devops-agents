"""Find the tickets that need a run. Scanning only reads: it never saves state, or an open run would hide itself."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from devops_agents.jira.client import JiraClient, parse_issue
from devops_agents.ticket_config import build_jql, load_jira_config
from devops_agents.ticket_models import JiraTicket, should_skip
from devops_agents.ticket_store import load_item


@dataclass
class ScanResult:
    new: list[JiraTicket] = field(default_factory=list)
    skipped: list[JiraTicket] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)


def scan(client: JiraClient, root: Path) -> ScanResult:
    result = ScanResult()
    for payload in client.search(build_jql(load_jira_config(root))):
        try:
            ticket = parse_issue(payload)
        except ValueError as exc:  # JQL already filters types; this is the second fence
            result.rejected.append((payload.get("key", "?"), str(exc)))
            continue
        if should_skip(load_item(root, ticket.key), ticket):
            result.skipped.append(ticket)
        else:
            result.new.append(ticket)
    return result
