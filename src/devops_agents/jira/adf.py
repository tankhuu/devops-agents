"""Atlassian Document Format to Markdown. Covers the nodes seen in ECOPFM tickets; unknown nodes keep their text."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

_INLINE = {"text", "hardBreak", "inlineCard", "blockCard", "mention", "emoji", "status", "date"}


def adf_to_markdown(node: Any) -> str:
    """Jira returns an ADF dict for API v3 (a plain string for v2, null when empty)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    return _blocks(node.get("content") if node.get("type") == "doc" else [node]).strip()


def _blocks(nodes: list[dict] | None) -> str:
    return "\n\n".join(text for text in (_block(node) for node in nodes or []) if text)


def _block(node: dict) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    content = node.get("content") or []
    if kind == "paragraph":
        return _inline(content)
    if kind == "heading":
        return "#" * int(attrs.get("level", 1)) + " " + _inline(content)
    if kind in ("bulletList", "orderedList", "taskList"):
        return _list(node)
    if kind == "codeBlock":
        body = "".join(child.get("text", "") for child in content)
        return f"```{attrs.get('language', '')}\n{body}\n```"
    if kind == "blockquote":
        return "\n".join("> " + line for line in _blocks(content).splitlines())
    if kind == "rule":
        return "---"
    if kind == "table":
        return _table(content)
    if kind in ("mediaSingle", "mediaGroup", "media"):
        return "[attachment]"
    if kind in _INLINE:
        return _inline_node(node)
    return _blocks(content)


def _inline(nodes: list[dict] | None) -> str:
    return "".join(_inline_node(node) for node in nodes or [])


def _inline_node(node: dict) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        out = node.get("text", "")
        for mark in node.get("marks") or []:
            name = mark.get("type")
            if name == "code":
                out = f"`{out}`"
            elif name == "strong":
                out = f"**{out}**"
            elif name == "em":
                out = f"*{out}*"
            elif name == "strike":
                out = f"~~{out}~~"
            elif name == "link":
                out = f"[{out}]({(mark.get('attrs') or {}).get('href', '')})"
        return out
    if kind == "hardBreak":
        return "\n"
    if kind in ("inlineCard", "blockCard"):
        return attrs.get("url", "")
    if kind == "mention":
        return attrs.get("text") or "@user"
    if kind == "emoji":
        return attrs.get("text") or attrs.get("shortName", "")
    if kind == "status":
        return f"[{attrs.get('text', '')}]"
    if kind == "date":
        try:
            return datetime.fromtimestamp(int(attrs["timestamp"]) / 1000, timezone.utc).date().isoformat()
        except (KeyError, ValueError, TypeError):
            return ""
    return _inline(node.get("content"))


def _list(node: dict) -> str:
    kind = node["type"]
    start = int((node.get("attrs") or {}).get("order", 1))
    lines: list[str] = []
    for index, item in enumerate(node.get("content") or []):
        if item.get("type") not in ("listItem", "taskItem"):  # a nested list sitting beside the items
            lines.extend("  " + line for line in _block(item).splitlines())
            continue
        if kind == "orderedList":
            marker = f"{start + index}."
        elif kind == "taskList":
            marker = "- [x]" if (item.get("attrs") or {}).get("state") == "DONE" else "- [ ]"
        else:
            marker = "-"
        if item["type"] == "taskItem":
            body = _inline(item.get("content"))
        else:
            body = "\n".join(text for text in (_block(child) for child in item.get("content") or []) if text)
        first, *rest = body.splitlines() or [""]
        lines.append(f"{marker} {first}")
        lines.extend("  " + line for line in rest)
    return "\n".join(lines)


def _table(rows: list[dict]) -> str:
    out: list[str] = []
    for index, row in enumerate(rows):
        cells = [" ".join(_blocks(cell.get("content")).split()).replace("|", "\\|") for cell in row.get("content") or []]
        out.append("| " + " | ".join(cells) + " |")
        if index == 0:
            out.append("|" + " --- |" * len(cells))
    return "\n".join(out)
