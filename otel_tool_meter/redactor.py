"""Recursive PII and secret redactor for OpenTelemetry span attributes."""

from __future__ import annotations

import re
from typing import Any


SENSITIVE_KEYS = {
    "authorization",
    "proxy-authorization",
    "api_key",
    "apikey",
    "x-api-key",
    "password",
    "passwd",
    "secret",
    "client_secret",
    "access_token",
    "refresh_token",
    "token",
    "cookie",
    "set-cookie",
    "private_key",
}

_VALUE_PATTERNS = [
    ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("API_KEY", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("BEARER", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}")),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
]

_PAN_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def redact_text(value: str) -> tuple[str, int]:
    """Replace sensitive substrings with typed placeholders; return (redacted, count)."""
    count = 0
    out = value
    for label, pattern in _VALUE_PATTERNS:
        out, n = pattern.subn(f"[REDACTED:{label}]", out)
        count += n

    def _replace_pan(match: re.Match[str]) -> str:
        nonlocal count
        raw = match.group(0)
        digits = re.sub(r"[ -]", "", raw)
        if luhn_valid(digits):
            count += 1
            return "[REDACTED:PAN]"
        return raw

    out = _PAN_RE.sub(_replace_pan, out)
    return out, count


def redact_value(val: Any, key_hint: str = "") -> tuple[Any, int]:
    """Recursively redact dicts, lists, and strings while respecting sensitive key names."""
    if key_hint and key_hint.lower().strip() in SENSITIVE_KEYS:
        return "[REDACTED:KEY]", 1

    if isinstance(val, str):
        return redact_text(val)
    if isinstance(val, dict):
        total = 0
        cleaned = {}
        for k, v in val.items():
            rv, n = redact_value(v, key_hint=str(k))
            cleaned[k] = rv
            total += n
        return cleaned, total
    if isinstance(val, list):
        total = 0
        cleaned_list = []
        for item in val:
            ri, n = redact_value(item)
            cleaned_list.append(ri)
            total += n
        return cleaned_list, total
    return val, 0
