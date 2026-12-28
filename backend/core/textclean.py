"""Shared cleanup for text received from external sources."""

import math
import re
from typing import Any

import ftfy

_UNSTORABLE = re.compile("[\\x00\\ud800-\\udfff]")
_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f]")

_EMBEDDED_PICTURE = re.compile(r"\[?data:image/[\w.+-]{1,40};base64,[a-z0-9+/=]*\]?", re.I)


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


def has_control_characters(value: str) -> bool:
    return _CONTROL.search(value) is not None


def link_text(value: str) -> str:
    """A link without line breaks and other control characters. Python's URL
    parser skips them, so a checked link could still add lines to an email."""
    return _CONTROL.sub("", value)


def without_pictures(value: str | None) -> str | None:
    """Text without the pictures pasted into it. Each is one unbroken run of up
    to 300,000 letters, which readers would see and which would hide the text
    after it from everything that reads only the start."""
    return _EMBEDDED_PICTURE.sub("", value) if value else value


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
