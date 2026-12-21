"""Normalization helpers shared by all adapters and the ingest pipeline
(Doc 04 sec 9 references this module for category classification).
"""

import re

from core.domains import LEGAL_SUFFIXES

# Word-boundary-safe: \bintern\b alone would still need care, since "intern"
# is a prefix of "internal" and "international" with NO boundary after it in
# either word - the trailing \b after the optional suffix group enforces that
# correctly (verified against real Greenhouse titles like "Internal Audit
# Lead" and "International Strategic Finance", which must NOT match).
_INTERNSHIP_PATTERN = re.compile(
    r"\b(intern(s|ship|ships)?|co-?op|trainee|apprentice(ship)?|"
    r"campus\s+(ambassador|intern(ship)?|programme|program)|graduate\s+student)\b",
    re.IGNORECASE,
)


# Shared by Python re (IGNORECASE) and PostgreSQL ~*; neither uses \b here.
NEW_GRAD_TITLE_PATTERN = (
    r"^graduate[ -]+(?![ -]*(recruit|admission|medical|student|loan|school|teaching|"
    r"research[ -]+assistant))|"
    r"(^|[^a-z])(new[ -]+(grads?|graduates?|college[ -]+grad(uate)?s?)|"
    r"(recent|university)[ -]+grad(uate)?s?|campus[ -]+(hire|hiring)|"
    r"[0-9]{4}[ -]+graduates?|phd[ -]+graduates?|"
    r"graduate[ -]+(program(me)?s?|schemes?))([^a-z]|$)"
)


def slugify(text: str) -> str:
    """Lower-case ASCII slug: runs of anything but a-z and 0-9 become one hyphen."""
    slug = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return re.sub(r"-+", "-", slug).strip("-")


def classify_category(title: str) -> str:
    """Rules-based category classification, Phase 1 (Doc 04 sec 9.3, Doc 05 sec 2.3).
    No AI - a placeholder for richer Phase-3/5 tagging."""
    if _INTERNSHIP_PATTERN.search(title):
        return "internship"
    return "job"


def normalize_title(title: str) -> str:
    """Lowercased, whitespace-collapsed title for dedup blocking/trigram matching (Doc 03 sec 7)."""
    return re.sub(r"\s+", " ", title).strip().lower()


_COMPANY_SUFFIX_PATTERN = re.compile(
    r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|llp|plc|gmbh|sa|ag)\.?$",
    re.IGNORECASE,
)


def normalize_company_name(name: str) -> str:
    """Lowercased, legal-suffix-stripped company name for dedup blocking (Doc 03 sec 7, Doc 04 sec 9.1)."""
    collapsed = re.sub(r"\s+", " ", name).strip().lower()
    stripped = _COMPANY_SUFFIX_PATTERN.sub("", collapsed).strip()
    stripped = stripped.rstrip(",.")
    return stripped or collapsed


def company_key(name: str) -> str:
    """Build an alphanumeric name key with repeated trailing legal suffixes removed."""
    tokens = re.sub(r"[\W_]+", " ", normalize_company_name(name)).split()
    while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)
