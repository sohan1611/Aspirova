"""Listing text as the pattern rules read it.

Whoever posts on a job board we read chooses this text. Some rules put several
optional spaces side by side, so a very long text, or thousands of blanks in a
row, could keep them busy for minutes and stall the crawl.
"""

import re

SCAN_LIMIT = 60_000
_BLANK_RUN = re.compile(r"\s{4,}")


def scan_text(text: str | None) -> str:
    """The first SCAN_LIMIT characters, with long blank runs shortened."""
    return _BLANK_RUN.sub(
        lambda run: "\n\n" if "\n" in run[0] or "\r" in run[0] else "   ",
        (text or "")[:SCAN_LIMIT],
    )


def replace_tags(text: str, replacement: str, names: str = "") -> str:
    """Replace tags: all of them, or only those matching the `names` pattern."""
    pattern = rf"</?(?:{names})\b[^>]*>" if names else r"<[^>]*>"
    # After the last ">" every "<" would search to the end of the text in vain.
    end = text.rfind(">") + 1
    return re.sub(pattern, replacement, text[:end], flags=re.I) + text[end:]
