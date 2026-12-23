"""Secret redaction, text truncation, and safe allowlist path matching."""

from __future__ import annotations

import re
from collections.abc import Sequence

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
            r"github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{12,}|"
            r"AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16})\b"
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"\b((?:api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|"
            r"password|passwd|client[_-]?secret)\s*[:=]\s*[\"']?)([^\s\"',;]{8,})([\"']?)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]\3",
    ),
)


def redact_secrets(text: str) -> str:
    """Replace common API keys, Bearer tokens, and private keys with [REDACTED]."""
    output = text
    for pattern, replacement in _SECRET_PATTERNS:
        output = pattern.sub(replacement, output)
    return output


def sanitize_text(text: str, max_length: int) -> str:
    """Trim, redact secrets, and enforce a bounded character length."""
    cleaned = redact_secrets(text.strip())
    if len(cleaned) <= max_length:
        return cleaned
    suffix = "... [truncated]"
    budget = max(0, max_length - len(suffix))
    return f"{cleaned[:budget].rstrip()}{suffix}"


def normalize_repo_path(file_path: str, workspace_root: str | None = None) -> str:
    """Normalize Windows/POSIX paths relative to an optional workspace root."""
    normalized = file_path.strip().replace("\\", "/")
    if workspace_root:
        clean_root = workspace_root.strip().replace("\\", "/").rstrip("/")
        if clean_root and normalized.lower().startswith(f"{clean_root.lower()}/"):
            normalized = normalized[len(clean_root) + 1 :]
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    return normalized


def matches_allowed_write_path(
    file_path: str,
    patterns: Sequence[str],
    workspace_root: str | None = None,
) -> bool:
    """Match a target path against glob patterns while rejecting path traversal."""
    normalized = normalize_repo_path(file_path, workspace_root)
    if not normalized or ".." in normalized.split("/"):
        return False
    for raw_pattern in patterns:
        pattern = raw_pattern.strip().replace("\\", "/").lstrip("./")
        if not pattern:
            continue
        if _glob_to_regex(pattern).match(normalized):
            return True
    return False


def _glob_to_regex(glob: str) -> re.Pattern[str]:
    parts: list[str] = ["^"]
    idx = 0
    length = len(glob)
    while idx < length:
        ch = glob[idx]
        if ch == "*":
            if idx + 1 < length and glob[idx + 1] == "*":
                if idx + 2 < length and glob[idx + 2] == "/":
                    parts.append("(?:.*/)?")
                    idx += 3
                else:
                    parts.append(".*")
                    idx += 2
            else:
                parts.append("[^/]*")
                idx += 1
        elif ch == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(ch))
            idx += 1
    parts.append("$")
    return re.compile("".join(parts), re.IGNORECASE)
