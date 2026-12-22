"""Deterministic, evidence-only listing validation. No clock reads or network calls."""

import math
import re
from datetime import datetime
from decimal import Decimal
from typing import Literal, TypedDict

from core.destination_facts import suspicious_apply_host
from core.eligibility_facts import SCAN_LIMIT
from core.timeutil import as_utc

QUALITY_VERSION = 1
OVERRIDE_KEY = "listing_quality_overrides"
CONFLICT_CODES = ("past_year_title", "seniority_conflict", "category_conflict")
CODES = (*CONFLICT_CODES, "pay_conflict", "date_conflict", "suspicious_destination")

_RECRUITING = r"intern(?:s|ships?)?|summer|winter|batch|campus|drive|hiring|graduates?|programmes?"
_CYCLE = re.compile(
    rf"\b(?:{_RECRUITING})\b[\s:(),-]+(?P<after>20\d{{2}})\b|"
    rf"\b(?P<before>20\d{{2}})\b[\s:(),-]+(?:{_RECRUITING})\b",
    re.I,
)
_PERIOD = re.compile(r"\b20\d{2}\s*[-–—/]\s*(?:20)?\d{2}\b")
_PRODUCT = re.compile(
    r"\b(?:sql server|office|windows server|visual studio|autocad|iso|iec|ieee|"
    r"standard|edition|version|founded(?: in)?|since|class of)\s*[:/-]?\s*$|"
    r"\b(?:ISO(?:/IEC)?|IEC|IEEE|ASTM|ANSI)\s*\d{3,6}\s*[:/-]\s*$",
    re.I,
)
_ROLE_OPENING = re.compile(
    r"^(?:(?:about (?:the|this) role|job description)\s*[:\n]\s*)?"
    r"(?:[^\n.!?]{1,70}?\s+is\s+hiring\s+for\s+(?:the\s+)?(?:role\s+of\s+)?|"
    r"(?:we(?:['’]re| are)|you(?:['’]ll| will))\s+"
    r"(?:hiring|looking for|seeking|be)\s+(?:for\s+)?|"
    r"(?:role|job title|position)\s*:\s*)"
    r"(?:(?:the\s+)?role\s+of\s+)?(?:an?\s+|the\s+)?(?P<role>[^.!?\n;]{3,130}?)"
    r"(?=\s*(?:[.!?;\n]|$|\b(?:to|who|with|for|responsibilities|requirements)\b))",
    re.I,
)
_NON_ROLE = re.compile(
    r"\b(?:team of|group of|report to|work with|mentor(?:ed)?|supervised|alongside|students?|undergraduates?)\b",
    re.I,
)
_INTERNSHIP_OPENING = re.compile(r"^this is an? (?:full[- ]time |part[- ]time )?internship\b", re.I)
_PERMANENT_OPENING = re.compile(
    r"^this is a permanent (?:full[- ]time )?(?:role|position|job)\b", re.I
)
_EVENT_TITLE = re.compile(r"\b(?:hackathon|case competition|coding contest)\s*$", re.I)
_EVENT_OPENING = re.compile(
    r"^(?:join|register for|participate in|welcome to)\b[^.!?\n]{0,100}"
    r"\b(?:hackathon|case competition|coding contest)\b",
    re.I,
)
_MIN_YEARS = re.compile(
    r"\b(?:"
    r"(?:a\s+)?(?:minimum(?:\s+of)?|at\s+least)\s+\d{1,2}\s*(?:\+\s*)?years?"
    r"(?:\s+of\s+(?:[\w-]+\s+){0,4}?experience)?|"
    r"\d{1,2}\s*\+\s*years?\s+(?:of\s+)?(?:[\w-]+\s+){0,4}?experience"
    r")\b",
    re.I,
)
_PEOPLE_MANAGEMENT = re.compile(
    r"\b(?:lead(?:ing)? and (?:grow|growing|develop|developing|manage|managing)|"
    r"lead|leading|manage|managing|supervise|supervising|oversee|overseeing)\s+"
    r"(?:(?:a|an|the|your)\s+)?(?:[\w&-]+\s+){0,3}?"
    r"(?:teams?|direct reports)\b",
    re.I,
)
_OPTIONAL = re.compile(
    r"\b(?:preferred|nice to have|a plus|not required|no minimum|desirable|ideally|"
    r"equivalent|up to)\b",
    re.I,
)
_COMPANY_EXPERIENCE = re.compile(
    r"\b(?:we|our team|the company)\s+(?:have|has|bring|brings|offer|offers)\b|"
    r"^\s*with\b[^,.]{0,100}\bexperience,\s+(?:we|our team)\b",
    re.I,
)
_ROLE_HEADING = re.compile(
    r"^(?P<role>(?:(?-i:[A-Z0-9][\w/-]*)\s+){0,3}?"
    r"(?:Senior|Sr|Principal|Staff|Director|Head of|Chief|VP|Vice President)\s+"
    r"[\w /&-]{1,75}?)\s*(?:\n|$)",
    re.I,
)
_CURRENCY_AMOUNT = re.compile(
    r"\b(?:base salary|salary|compensation|stipend|pay)\s*(?::|\bis\b|\bof\b)\s*"
    r"(?P<amount>(?:(?P<prefix>INR|USD|EUR|GBP|CAD|AUD|SGD|JPY|₹|€|£)"
    r"\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*(?P<suffix>INR|USD|EUR|GBP|CAD|AUD|SGD|JPY)))",
    re.I,
)
_MAX_DEADLINE_YEARS = 5


class Finding(TypedDict):
    code: str
    severity: Literal["conflict", "review"]
    evidence: str


def experience_evidence(description: str | None) -> dict:
    """Extract the first stated minimum and an actual team management duty."""
    result = {}
    for clause in re.split(r"[\n.!?;]+", (description or "")[:SCAN_LIMIT]):
        if _OPTIONAL.search(clause) or _COMPANY_EXPERIENCE.search(clause):
            continue
        minimum = _MIN_YEARS.search(clause)
        if (
            minimum
            and "minimum_years" not in result
            and not re.match(
                r"\s+of\s+(?:age|commitment|availability)\b", clause[minimum.end() :], re.I
            )
        ):
            years = int(re.search(r"\d+", minimum[0])[0])
            result["minimum_years"] = {"value": years, "evidence": minimum[0]}
        management = _PEOPLE_MANAGEMENT.search(clause)
        if management and "people_management" not in result:
            tail = clause[management.end() :]
            if not re.match(
                r"\s+(?:projects?|budgets?|schedules?|meetings?|workflows?)\b", tail, re.I
            ):
                result["people_management"] = {"value": True, "evidence": management[0]}
    return result


def title_mentions_cycle(title: str) -> bool:
    return _CYCLE.search(title) is not None


def _past_cycle(
    title: str, category: str | None, posted: datetime | None, deadline: datetime | None
) -> str | None:
    if posted is None:
        return None
    if category in {"competition", "hackathon"} and deadline and deadline > posted:
        return None
    for match in _CYCLE.finditer(title):
        group = "after" if match["after"] else "before"
        year = int(match[group])
        start = match.start(group)
        if year >= posted.year or any(
            a.start() <= start < a.end() for a in _PERIOD.finditer(title)
        ):
            continue
        if _PRODUCT.search(title[:start]) or re.search(r"\b(?:batch|graduat\w*)\b", match[0], re.I):
            continue
        if year == posted.year - 1 and re.search(r"\bwinter\b", match[0], re.I):
            continue
        return match[0]
    return None


def _pay_issue(description: str, compensation: dict) -> str | None:
    low, high = (compensation.get(key) for key in ("min", "max"))

    def numeric(value):
        if isinstance(value, Decimal):
            return value.is_finite()
        return type(value) is int or (type(value) is float and math.isfinite(value))

    if numeric(low) and numeric(high) and low > high:
        return f"min={low}, max={high}"
    stated = _CURRENCY_AMOUNT.search(description)
    if compensation.get("unpaid") is True:
        for amount in (low, high):
            if numeric(amount) and amount > 0:
                return f"unpaid=true, amount={amount}"
        if stated and re.search(r"[1-9]", stated["amount"]):
            return stated["amount"]
    currency = compensation.get("currency")
    if isinstance(currency, str) and stated:
        token = (stated["prefix"] or stated["suffix"]).upper()
        stated_currency = {"₹": "INR", "€": "EUR", "£": "GBP"}.get(token, token)
        if stated_currency != currency.upper():
            return stated["amount"]
    return None


def validate_listing(
    title: str | None,
    category: str | None,
    description: str | None,
    meta: dict | None,
    posted_at: datetime | None,
    first_seen_at: datetime | None,
    deadline: datetime | None,
    apply_url: str | None,
    compensation: dict | None = None,
    *,
    destination: dict | None = None,
) -> list[Finding]:
    """Return findings in rule order. Dates use only supplied listing evidence."""
    from core.role_level import classify_role_level, clearly_senior_title

    title = title or ""
    description = (description or "")[:SCAN_LIMIT]
    posted = as_utc(posted_at) if posted_at is not None else None
    first_seen = as_utc(first_seen_at) if first_seen_at is not None else None
    due = as_utc(deadline) if deadline is not None else None
    findings: list[Finding] = []
    old_cycle = _past_cycle(title, category, posted, due)
    if old_cycle:
        findings.append({"code": "past_year_title", "severity": "conflict", "evidence": old_cycle})

    start = description[:500].lstrip()
    opening = _ROLE_OPENING.match(start) or _ROLE_HEADING.match(start)
    stated_role = opening["role"].strip(" \"'") if opening else ""
    level = classify_role_level(title, category, meta, overrides={})["level"]
    stated_level = classify_role_level(stated_role, overrides={})["level"] if stated_role else None
    if (
        stated_level == "experienced"
        and clearly_senior_title(stated_role)
        and not _NON_ROLE.search(stated_role)
    ):
        if level in {"internship", "apprenticeship", "graduate"} or category == "internship":
            findings.append(
                {"code": "seniority_conflict", "severity": "conflict", "evidence": stated_role}
            )

    event = _EVENT_OPENING.match(start)
    if category in {"job", "internship"} and _EVENT_TITLE.search(title) and event:
        findings.append({"code": "category_conflict", "severity": "conflict", "evidence": event[0]})
    elif category in {"job", "competition", "hackathon"} and level == "internship":
        internship = _INTERNSHIP_OPENING.match(start)
        if internship or stated_level == "internship":
            findings.append(
                {
                    "code": "category_conflict",
                    "severity": "conflict",
                    "evidence": internship[0] if internship else stated_role,
                }
            )
    elif (
        category == "internship" and classify_role_level(title, overrides={})["level"] == "unknown"
    ):
        permanent = _PERMANENT_OPENING.match(start)
        if permanent:
            findings.append(
                {"code": "category_conflict", "severity": "conflict", "evidence": permanent[0]}
            )

    if compensation is None:
        compensation = (meta or {}).get("compensation")
    pay = _pay_issue(description, compensation) if isinstance(compensation, dict) else None
    if pay:
        findings.append({"code": "pay_conflict", "severity": "review", "evidence": pay})
    anchor = posted or first_seen
    if due and (
        (posted is not None and due < posted)
        or (anchor is not None and due.year - anchor.year > _MAX_DEADLINE_YEARS)
    ):
        findings.append(
            {"code": "date_conflict", "severity": "review", "evidence": due.isoformat()}
        )
    host = suspicious_apply_host(apply_url, destination)
    if host:
        findings.append({"code": "suspicious_destination", "severity": "review", "evidence": host})
    return findings


def derive_listing_quality(opportunity) -> dict:
    """Build the stored value from canonical inputs, independent of overrides."""
    from core.role_level import classify_role_level, experience_role_evidence

    kind = opportunity.posted_at_kind
    posted = opportunity.posted_at if kind in {None, "published"} else None
    experience = experience_evidence(opportunity.description_raw)
    previous = classify_role_level(
        opportunity.title, opportunity.category, opportunity.meta, overrides={}
    )
    return {
        "v": QUALITY_VERSION,
        "issues": validate_listing(
            opportunity.title,
            opportunity.category,
            opportunity.description_raw,
            opportunity.meta,
            posted,
            opportunity.first_seen_at,
            opportunity.deadline,
            opportunity.apply_url,
            destination=opportunity.destination_facts,
        ),
        "experience": experience,
        "experienced_role": (
            experience_role_evidence(opportunity.title, experience)
            if previous["level"] == "unknown"
            else None
        ),
    }


def findings(
    quality: dict | None, meta: dict | None, *, severity: str | None = None
) -> list[Finding]:
    """Apply independent, durable reviewer decisions to derived findings."""
    overrides = (meta or {}).get(OVERRIDE_KEY)
    decisions = overrides if isinstance(overrides, dict) else {}
    effective = {issue["code"]: issue for issue in (quality or {}).get("issues", [])}
    for code, decision in decisions.items():
        if not isinstance(decision, dict):
            continue
        if decision.get("state") == "clear":
            effective.pop(code, None)
        elif decision.get("state") == "confirmed" and decision.get("finding"):
            effective[code] = decision["finding"]
    return [
        effective[code]
        for code in CODES
        if code in effective and (severity is None or effective[code]["severity"] == severity)
    ]
