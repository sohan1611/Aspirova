"""Bounded, deterministic spelling corrections for zero-result searches."""

import re
from collections import defaultdict
from collections.abc import Iterable
from threading import Lock
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import Company, Opportunity
from pipeline.normalize import normalize_company_name

ROLE_TERMS = (
    "accounting analyst business data design designer developer engineer engineering finance "
    "healthcare marketing medicine operations product research sales science software writer"
).split()
TOKEN = re.compile(r"[^\W_]+")
PLAIN_QUERY = re.compile(r"[^\W_]+(?:\s+[^\W_]+)*")
COMPANY_TERMS_TTL = 6 * 60 * 60
_company_terms_lock = Lock()
_company_terms: dict[int, dict[str, int]] = {}
_company_terms_expires = 0.0


def _normalize(term: str) -> str:
    return " ".join(term.casefold().split())


def _active_company_terms(db: Session) -> dict[int, dict[str, int]]:
    global _company_terms, _company_terms_expires
    with _company_terms_lock:
        if monotonic() < _company_terms_expires:
            return _company_terms

        # Listing volume measures popularity. The model has no short-name column;
        # its normalized name removes legal suffixes, e.g. "Acme, Inc." -> "acme".
        rows = db.execute(
            select(Company.name, Company.name_normalized, func.count())
            .join(Opportunity, Opportunity.company_id == Company.id)
            .where(Opportunity.status == "active")
            .group_by(Company.id)
        )
        terms: dict[int, dict[str, int]] = defaultdict(dict)
        for name, short_name, count in rows:
            for term in {name, short_name or normalize_company_name(name)}:
                term = _normalize(term)
                if term:
                    bucket = terms[len(term)]
                    bucket[term] = max(bucket.get(term, 0), count)

        _company_terms = terms
        _company_terms_expires = monotonic() + COMPANY_TERMS_TTL
        return _company_terms


def _edit_limit(term: str) -> int:
    letters = sum(char.isalpha() for char in term)
    return 0 if letters < 4 else 1 if letters < 7 else 2


def _edit_distance(left: str, right: str, limit: int) -> int:
    """Banded Damerau-Levenshtein (optimal string alignment) for adjacent swaps."""
    outside = limit + 1
    older: dict[int, int] = {}
    previous = {j: j for j in range(min(len(right), limit) + 1)}
    for i, char in enumerate(left, 1):
        current = {0: i} if i <= limit else {}
        for j in range(max(1, i - limit), min(len(right), i + limit) + 1):
            current[j] = min(
                previous.get(j, outside) + 1,
                current.get(j - 1, outside) + 1,
                previous.get(j - 1, outside) + (char != right[j - 1]),
            )
            if i >= 2 and j >= 2 and char == right[j - 2] and left[i - 2] == right[j - 1]:
                current[j] = min(current[j], older.get(j - 2, outside) + 1)
        if min(current.values(), default=outside) > limit:
            return outside
        older, previous = previous, current
    return previous.get(len(right), outside)


def corrected_query(db: Session, query: str, categories: Iterable[str]) -> str | None:
    tokens = {token.casefold() for token in TOKEN.findall(query)}
    phrase = _normalize(query) if PLAIN_QUERY.fullmatch(query) else None
    if not (phrase and _edit_limit(phrase)) and not any(_edit_limit(token) for token in tokens):
        return None

    company_terms = _active_company_terms(db)
    fixed_terms: dict[int, set[str]] = defaultdict(set)
    for term in (*categories, *ROLE_TERMS):
        fixed_terms[len(term)].add(term)

    def best_match(term: str, *, whole: bool = False) -> tuple[int, int, str]:
        limit = _edit_limit(term)
        if (
            not limit
            or term in company_terms.get(len(term), ())
            or term in fixed_terms.get(len(term), ())
        ):
            return 0, 0, term
        best = (limit + 1, 0, term)
        for length in range(len(term) - limit, len(term) + limit + 1):
            companies = company_terms.get(length, {})
            for candidate in companies.keys() | fixed_terms.get(length, set()):
                if not whole and not TOKEN.fullmatch(candidate):
                    continue
                distance = _edit_distance(term, candidate, min(limit, best[0]))
                if distance <= limit:
                    best = min(best, (distance, -companies.get(candidate, 0), candidate))
        return best if best[0] <= limit else (0, 0, term)

    if phrase is not None:
        # A known company name may return zero under the current filters.
        if phrase in company_terms.get(len(phrase), ()):
            return None
        phrase_match = best_match(phrase, whole=True)
        if " " not in phrase:
            distance, _, candidate = phrase_match
            return candidate if distance and len(candidate) <= 200 else None

    corrections = {token: best_match(token) for token in tokens}
    edits = []

    def replace(match: re.Match[str]) -> str:
        original = match[0]
        distance, popularity, candidate = corrections[original.casefold()]
        if not distance:
            return original
        edits.append((distance, popularity))
        return candidate

    corrected = TOKEN.sub(replace, query)
    candidates = []
    if edits and len(corrected) <= 200:
        candidates.append(
            (sum(edit[0] for edit in edits), min(edit[1] for edit in edits), corrected)
        )
    if phrase is not None:
        distance, popularity, candidate = phrase_match
        if distance and len(candidate) <= 200:
            candidates.append((distance, popularity, candidate))
    return min(candidates)[2] if candidates else None
