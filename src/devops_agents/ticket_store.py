"""Persist ticket runs under var/. Not a source of truth; the wiki only changes through a curator pull request."""

from __future__ import annotations

import json
import re
from pathlib import Path

from devops_agents.redact import redact
from devops_agents.ticket_models import TicketWorkItem

KEY = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
RUN_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def _check(pattern: re.Pattern[str], value: str, label: str) -> str:
    if not pattern.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def item_path(repo_root: Path, ticket_key: str) -> Path:
    return repo_root / "var" / "tickets" / f"{_check(KEY, ticket_key, 'ticket key')}.json"


def run_dir(repo_root: Path, ticket_key: str, run_id: str) -> Path:
    _check(KEY, ticket_key, "ticket key")
    return repo_root / "var" / "runs" / ticket_key / _check(RUN_ID, run_id, "run id")


def save_item(repo_root: Path, item: TicketWorkItem) -> Path:
    path = item_path(repo_root, item.ticket_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(item.to_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def load_item(repo_root: Path, ticket_key: str) -> TicketWorkItem | None:
    path = item_path(repo_root, ticket_key)
    if not path.is_file():
        return None
    return TicketWorkItem.from_dict(json.loads(path.read_text(encoding="utf-8")))


def write_artifact(repo_root: Path, ticket_key: str, run_id: str, name: str, text: str) -> Path:
    """Write one run artifact. Text is redacted first, so a secret never reaches disk."""
    path = run_dir(repo_root, ticket_key, run_id) / _check(ARTIFACT_NAME, name, "artifact name")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(redact(text), encoding="utf-8")
    return path
