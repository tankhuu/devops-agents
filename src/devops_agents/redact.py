"""Mask secrets before text leaves the machine: PR bodies, Slack messages, wiki pages, artifacts."""

from __future__ import annotations

import re

MASK = "[REDACTED]"

_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bxapp-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bATATT[A-Za-z0-9_=-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
)
# Keep the name, hide the value: "Authorization: Bearer abc" -> "Authorization: Bearer [REDACTED]"
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_AZURE = re.compile(r"(?i)\b(AccountKey=|SharedAccessSignature=|sig=)[^;&\s]+")
_ASSIGNMENT = re.compile(
    r"(?i)\b((?:password|passwd|secret|token|api[_-]?key|client[_-]?secret)\s*[:=]\s*)(?!\[REDACTED\])[^\s,;\"']+"
)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(MASK, text)
    text = _BEARER.sub(rf"\1{MASK}", text)
    text = _AZURE.sub(rf"\1{MASK}", text)
    return _ASSIGNMENT.sub(rf"\1{MASK}", text)


def contains_secret(text: str) -> bool:
    return redact(text) != text
