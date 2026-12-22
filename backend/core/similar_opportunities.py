"""Rank a bounded candidate set. Require role or skill evidence for every result."""

import re
from datetime import datetime

from core import models
from core.destination_facts import REPOST_SOURCES
from core.domains import role_domains
from core.eligibility_facts import campus_key, campus_restriction, regions_for_country
from core.freshness import cadence, last_verified
from core.listing_quality import derive_listing_quality, findings
from core.normalize import normalize_title
from core.role_level import classify_role_level

# Broad skills help break ties. Alone they do not establish role similarity.
_COMMON_SKILLS = frozenset(
    {
        "communication",
        "python",
        "sql",
        "excel",
        "microsoft excel",
        "git",
        "javascript",
        "project management",
        "problem solving",
        "english",
        "leadership",
        "teamwork",
    }
)
_ELIGIBILITY_KEYS = ("grad_years", "stages", "degree_levels", "campuses", "work_authorization")
_EVENT_CATEGORIES = {"competition", "hackathon"}


# The hiring team's name, not the role: "Area Manager Intern, University Recruiting".
_HIRING_TEAM = re.compile(r"\b(?:university|campus|early careers?) recruit(?:ing|ment)\b", re.I)
_TITLE_NOISE = re.compile(
    r"\b(?:interns?|internships?|co-?op|trainee|summer|winter|spring|fall|autumn|remote|20\d\d)\b",
    re.I,
)
_GENERIC_NAMES = frozenset(
    {"team lead", "assistant manager", "deputy manager", "senior manager", "associate manager"}
)


def similar_domains(title: str) -> set[str]:
    return set(role_domains(_HIRING_TEAM.sub(" ", title)))


def _role_names(title: str) -> set[str]:
    """Adjacent word pairs, used only when a title belongs to no known domain."""
    names = set()
    for part in re.split(r"[^\w\s&/+-]+|\s[-\u2013\u2014]\s", _HIRING_TEAM.sub(" ", title)):
        words = re.findall(r"[^\W\d_]{2,}", _TITLE_NOISE.sub(" ", part).casefold())
        names |= {f"{left} {right}" for left, right in zip(words, words[1:], strict=False)}
    return names - _GENERIC_NAMES


def _skills(row: models.Opportunity) -> set[str]:
    return {value.casefold() for value in (row.skills or []) if isinstance(value, str)}


def _quality(row: models.Opportunity) -> dict:
    return row.listing_quality if row.listing_quality is not None else derive_listing_quality(row)


def _facts(row: models.Opportunity) -> dict:
    facts = row.eligibility_facts or {}
    if row.listing_quality is None and "campuses" not in facts:
        campus = campus_restriction(row.title, row.description_raw)
        if campus:
            return {**facts, "campuses": campus}
    return facts


def _values(facts: dict, key: str) -> set:
    values = facts.get(key, {}).get("value")
    if not isinstance(values, list):
        return set()
    if key == "campuses":
        return {campus_key(value) for value in values}
    return set(values)


def _type_score(target: models.Opportunity, row: models.Opportunity) -> int:
    if target.category == row.category and row.category:
        return 4
    return 2 if {target.category, row.category} <= _EVENT_CATEGORIES else 0


def _location_score(target, row, target_facts: dict, row_facts: dict) -> float:
    if row.is_remote:
        regions = _values(row_facts, "remote_regions")
        if target.country and regions and regions.isdisjoint(regions_for_country(target.country)):
            return -3
        if target.is_remote:
            other_regions = _values(target_facts, "remote_regions")
            if regions and other_regions and regions.isdisjoint(other_regions):
                return -2
            return 2
    if row.location and target.location and row.location.casefold() == target.location.casefold():
        return 3
    return 1 if row.country and row.country == target.country else 0


def _source_score(row: models.Opportunity, now: datetime) -> float:
    verified = last_verified(row)
    freshness = (
        max(
            0.0,
            1.0
            - (now - verified).total_seconds() / (cadence(row.primary_source).stale_hours * 3600),
        )
        if verified
        else 0.0
    )
    facts = row.destination_facts or {}
    if facts.get("employer_verified"):
        return 2 + freshness
    if facts.get("aggregator_warning") or row.primary_source in REPOST_SOURCES:
        return freshness
    return 0.5 + freshness


def _duplicate_key(row: models.Opportunity) -> tuple:
    if row.company_id is None:
        return (None, row.id)
    return (row.company_id, normalize_title(row.title))


def rank_similar(
    target: models.Opportunity,
    candidates: list[models.Opportunity],
    *,
    now: datetime,
    limit: int,
) -> list[tuple[models.Opportunity, bool]]:
    target_quality = _quality(target)
    target_level = classify_role_level(
        target.title, target.category, target.meta, target.slug, quality=target_quality
    )["level"]
    target_domains = similar_domains(target.title)
    target_names = _role_names(target.title) if not target_domains else set()
    target_skills = _skills(target)
    target_facts = _facts(target)
    scored = []
    for row in candidates:
        quality = _quality(row)
        if findings(quality, row.meta, severity="conflict"):
            continue
        score = _type_score(target, row)
        if not score:
            continue
        level = classify_role_level(row.title, row.category, row.meta, row.slug, quality=quality)[
            "level"
        ]
        if "unknown" not in {target_level, level} and (target_level != level):
            continue
        row_facts = _facts(row)
        eligibility = [(_values(target_facts, k), _values(row_facts, k)) for k in _ELIGIBILITY_KEYS]
        if any(left and right and left.isdisjoint(right) for left, right in eligibility):
            continue
        row_domains = similar_domains(row.title)
        domain_match = bool(target_domains & row_domains) or bool(
            target_names and target_names & _role_names(row.title)
        )
        overlap = target_skills & _skills(row)
        distinctive = overlap - _COMMON_SKILLS
        if target_domains and row_domains and not domain_match and len(distinctive) < 2:
            continue
        if not (domain_match or distinctive):
            continue
        # A broad domain match with disjoint skill sets is only same-market discovery.
        broader = not overlap and bool(target_skills and _skills(row))
        if broader and (
            row.category != target.category or not row.country or row.country != target.country
        ):
            continue
        score += 5 * domain_match + min(12, 4 * len(distinctive)) + 0.5 * len(overlap)
        score += _location_score(target, row, target_facts, row_facts)
        score += sum(bool(left & right) for left, right in eligibility)
        score += 1.5 if level != "unknown" and target_level == level else 0
        score += 0.5 if row.company_id is not None and row.company_id == target.company_id else 0
        score += _source_score(row, now)
        scored.append((broader, -score, row.id, row))

    results = []
    duplicates = {_duplicate_key(target)}
    for broader, _, _, row in sorted(scored, key=lambda item: item[:3]):
        key = _duplicate_key(row)
        if key in duplicates:
            continue
        duplicates.add(key)
        results.append((row, broader))
        if len(results) == limit:
            break
    return results
