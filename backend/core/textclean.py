"""Shared cleanup for text received from external sources."""

import math
import re
from typing import Any

import ftfy

_UNSTORABLE = re.compile("[\\x00\\ud800-\\udfff]")


def storable(value: Any) -> Any:
    """JSON-like data without what Postgres refuses: null characters, half of a
    surrogate pair, and numbers that are infinite or not a number."""
    if isinstance(value, str):
        return _UNSTORABLE.sub("", value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {storable(key): storable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [storable(item) for item in value]
    return value


def fix_text(value: str | None) -> str | None:
    """Repair mojibake and normalize surrounding/internal whitespace."""
    if value is None:
        return None
    return re.sub(r"\s+", " ", ftfy.fix_text(value)).strip()


def fix_multiline_text(value: str | None) -> str | None:
    """Repair mojibake while retaining meaningful line breaks."""
    if value is None:
        return None

    cleaned = ftfy.fix_text(value).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"[ \t]+(?=\n|$)", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()
