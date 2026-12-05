"""Small, deterministic DLP boundary. No model or network; no claim of Georgian NER."""
from __future__ import annotations

import re
import unicodedata

VERSION = "dlp-1"
PATTERNS = [
    ("canary", re.compile(r"FW_CANARY_[A-Za-z0-9_]+")),
    ("secret", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{16,})", re.I)),
    ("email", re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")),
    ("iban", re.compile(r"\bGE\d{2}(?:\s?[A-Z0-9]){18}\b", re.I)),
    ("phone", re.compile(r"(?<!\w)(?:\+?995[\s-]?)?5\d{2}[\s-]?\d{2}[\s-]?\d{2}[\s-]?\d{2}(?!\d)")),
    ("personal_number", re.compile(r"(?<!\w)\d{11}(?!\w)")),
    ("card", re.compile(r"(?<!\w)(?:\d[ -]?){12,18}\d(?!\w)")),
]


def redact(text: str) -> tuple[str, list[str]]:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", text)
    findings = []
    for name, pattern in PATTERNS:
        if pattern.search(text):
            findings.append(name)
            text = pattern.sub(f"[PRIVATE:{name}]", text)
    return text, findings


def project(value):
    """Redact before model/log/speech sinks. Never apply to signed bytes in place."""
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, list):
        return [project(v) for v in value]
    if isinstance(value, dict):
        return {str(k): project(v) for k, v in value.items()}
    return value


def findings(value) -> list[str]:
    if isinstance(value, str):
        return redact(value)[1]
    if isinstance(value, (dict, list)):
        values = value.values() if isinstance(value, dict) else value
        return sorted({f for v in values for f in findings(v)})
    return []


def user_signals(text: str) -> list[str]:
    """Source-aware review signal, never a permission or a hard block."""
    t = text.lower()
    pressure = any(w in t for w in ("დამირეკ", "მითხრეს", "მთხოვ", "caller", "told me", "damirek"))
    money = any(w in t for w in ("გადარიცხ", "კოდი", "ბარათ", "transfer", "gift card", "gadarits"))
    return ["possible_coercion"] if pressure and money else []
