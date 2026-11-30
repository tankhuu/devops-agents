"""Locate the repository that holds runtimes, checklists, and the wiki."""

from __future__ import annotations

from pathlib import Path


def find_repo_root(start: Path | None = None) -> Path:
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "wiki" / "SCHEMA.md").is_file() and (candidate / "runtimes").is_dir():
            return candidate
    raise FileNotFoundError(f"devops-agents repo root not found from {current}")
