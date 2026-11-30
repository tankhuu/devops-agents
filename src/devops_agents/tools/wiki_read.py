"""Read wiki pages. Query starts at index.md and never rewrites a page."""

from __future__ import annotations

from pathlib import Path


def read_page(wiki_dir: Path, relative: str) -> str:
    path = inside_wiki(wiki_dir, relative)
    if not path.is_file():
        raise FileNotFoundError(relative)
    return path.read_text(encoding="utf-8")


def read_index(wiki_dir: Path) -> str:
    return read_page(wiki_dir, "index.md")


def inside_wiki(wiki_dir: Path, relative: str) -> Path:
    root = wiki_dir.resolve()
    path = (root / relative).resolve()
    if path != root and root not in path.parents:
        raise ValueError(f"wiki path escapes the wiki: {relative}")
    return path
