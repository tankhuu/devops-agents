"""Persist incident state outside the wiki. The wiki only changes through a curator pull request."""

from __future__ import annotations

import json
from pathlib import Path

from devops_agents.models import Incident


def incident_dir(repo_root: Path) -> Path:
    return repo_root / "var" / "incidents"


def save_incident(repo_root: Path, incident: Incident) -> Path:
    directory = incident_dir(repo_root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{incident.id}.json"
    path.write_text(json.dumps(incident.to_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def load_incident(repo_root: Path, incident_id: str) -> Incident:
    path = incident_dir(repo_root) / f"{incident_id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    return Incident.from_dict(payload)
