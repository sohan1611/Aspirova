"""Which opportunities are visible, and the optional filters readers can apply.

These SQLAlchemy expressions are the single definition of listing visibility
(stale, closed, experienced-only, school-only) and of every feed and search
filter. The API routes, the digests and alerts in pipeline/, and several
scripts build their queries from here, so they all share one definition.

Bad reader input (an unknown visa or stage value, an out-of-range grad year or
posted_within) raises HTTPException(422), which the API returns as is.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from sys import float_info

from fastapi import HTTPException
from sqlalchemy import Float, and_, case, cast, false, func, literal, not_, or_, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB

from core import models, role_level
from core.domains import ROLE_TERMS as ROLE_TERMS
from core.eligibility import ELIGIBLE_EXPERIENCED_ONLY_META_KEY
from core.eligibility_facts import regions_for_country
from core.freshness import STALE_AFTER_DAYS as STALE_AFTER_DAYS
from core.freshness import age_stale_expression, is_age_stale, stale_expression
from core.organisers import ORGANISER_TYPE_LABELS, organiser_type_expression
from core.role_level import (
    CLEARLY_SENIOR_TITLE_PATTERN,
    EXPLICIT_TITLE_RULES,
    NOT_SENIOR_TITLE_PATTERN,
    RoleLevelOverride,
)
from core.pay_format import (
    INR_PER_UNIT,
    MAX_PLAUSIBLE_HOURLY_INR,
    MAX_PLAUSIBLE_MONTHLY_INR,
    MAX_PLAUSIBLE_RANGE_RATIO,
    PERIOD_TO_MONTH,
)
from core.timeutil import as_utc
from core.normalize import NEW_GRAD_TITLE_PATTERN, _INTERNSHIP_PATTERN

SOURCE_GROUPS = {
    # Official bodies publish their own notices, just as employers do via ATS.
    "direct": [
        "greenhouse",
        "lever",
        "ashby",
        "smartrecruiters",
        "amazon",
        "meity_careers",
        "nic_dii",
        "drdo",
        "nec_internships",
        "isro",
    ],
    "unstop": ["unstop"],
    "remoteok": ["remoteok"],
    "devpost": ["devpost"],
}

COMP_TYPE_LABELS = {
    "online_coding_challenge": "Online coding challenge",
    "general_competition": "General competition",
    "case_competition": "Case competition",
    "innovation_challenge": "Innovation challenge",
    "hiring_challenge": "Hiring challenge",
    "events": "Events",
}
REGISTRATION_LABELS = {"free": "Free", "paid": "Paid"}
DEADLINE_WITHIN_DAYS = (1, 3, 7, 30)
COMPETITION_MODE_LABELS = {
    "online": "Online",
    "offline": "In person",
    "hybrid": "Hybrid",
}

SENIOR_TITLE_PATTERN = (
    r"(^|[^a-z])(senior|sr|staff|principal|director|vp|vice president|president|"
    r"chief|cto|ceo|coo|cfo|cxo|head of|lead|manager|architect|distinguished|"
    r"fellow|executive|counsel)([^a-z]|$)"
)

# Reuse the category classifier's intern tokens, replacing Python's word
# boundaries with boundaries shared by Python re and PostgreSQL ~*.
EARLY_CAREER_TITLE_PATTERNS = (
    NEW_GRAD_TITLE_PATTERN,
    r"(^|[^a-z])"
    + _INTERNSHIP_PATTERN.pattern.removeprefix(r"\b").removesuffix(r"\b")
    + r"([^a-z]|$)",
    r"(^|[^a-z])entry[ -]+level([^a-z]|$)",
)


def is_early_career_title(title: str) -> bool:
    """Explicit student/graduate titles override broad senior-title matches."""
    return not re.search(SENIOR_TITLE_PATTERN, title, re.IGNORECASE) or any(
        re.search(pattern, title, re.IGNORECASE) for pattern in EARLY_CAREER_TITLE_PATTERNS
    )


# NOT_SENIOR_TITLE_PATTERN is shared with core.role_level. A matching title is kept even when
# it also matches the senior pattern. Checked against
# 1,216 live titles: "Member of Technical Staff - New Grad" and "Senior Engineer ... (Master's
# New Graduate | 0-2 Years Experience)" are real entry-level roles. Staff Accountant and
# Staff Writer are entry-level titles too. A wrongly kept role costs one noisy card; a wrongly
# dropped one is an alert the student never gets, so this errs towards keeping.

# False (default) -> exclude only rows whose eligibility is School Students and nothing
#                    else. A competition open to school students AND undergraduates is
#                    still relevant to Aspirova's audience.
# True            -> exclude any row whose eligibility mentions School Students at all.
SCHOOL_AUDIENCE_STRICT = False


def preferred_country_rank(country: str):
    """Prefer local roles, then remote roles without a country, then elsewhere."""
    return case(
        (models.Opportunity.country == country.upper(), 0),
        (
            and_(
                models.Opportunity.is_remote.is_(True),
                func.btrim(func.coalesce(models.Opportunity.country, "")) == "",
            ),
            1,
        ),
        else_=2,
    )


_EXPLICIT_STUDENT_TITLE_PATTERN = "|".join(f"(?:{pattern})" for pattern, _ in EXPLICIT_TITLE_RULES)
_INTERN_OR_APPRENTICE_TITLE_PATTERN = "|".join(
    f"(?:{pattern})"
    for pattern, level in EXPLICIT_TITLE_RULES
    if level in {"internship", "apprenticeship"}
)
_ROLE_LEVEL_RANKS = {"internship": 0, "apprenticeship": 0, "experienced": 2}


def role_rank_fallback_expression(opportunity=models.Opportunity):
    """Round-one rank-only CASE, without query-time overrides.

    CASE guards keep the intern/apprentice regex behind an early-title hit and
    the exception replacement behind a senior-title hit. Graduate and unknown
    both rank one, so no junior/associate classification is needed here.
    """
    title = func.coalesce(opportunity.title, "")
    return case(
        *[
            (
                title.op("~*")(_EXPLICIT_STUDENT_TITLE_PATTERN),
                case((title.op("~*")(_INTERN_OR_APPRENTICE_TITLE_PATTERN), 0), else_=1),
            ),
            (opportunity.category == "internship", 0),
            (
                opportunity.meta[ELIGIBLE_EXPERIENCED_ONLY_META_KEY]
                == cast(literal("true"), JSONB),
                2,
            ),
            (
                title.op("~*")(CLEARLY_SENIOR_TITLE_PATTERN),
                case(
                    (
                        func.regexp_replace(title, NOT_SENIOR_TITLE_PATTERN, " ", "gi").op("~*")(
                            CLEARLY_SENIOR_TITLE_PATTERN
                        ),
                        2,
                    ),
                    else_=1,
                ),
            ),
        ],
        else_=1,
    )


def student_rank_expression(
    opportunity=models.Opportunity,
    *,
    overrides: Mapping[str, RoleLevelOverride] | None = None,
):
    """Overrides first, then the stored rank; regexes only for legacy NULL rows."""
    overrides = role_level.ROLE_LEVEL_OVERRIDES if overrides is None else overrides
    rank = func.coalesce(opportunity.role_rank, role_rank_fallback_expression(opportunity))
    clauses = []
    for value in (0, 1, 2):
        slugs = [
            slug
            for slug, row in overrides.items()
            if _ROLE_LEVEL_RANKS.get(row["level"], 1) == value
        ]
        if slugs:
            clauses.append((opportunity.slug.in_(slugs), value))
    return case(*clauses, else_=rank) if clauses else rank


def source_publication_date():
    opportunity = models.Opportunity
    return case(
        (
            or_(opportunity.posted_at_kind.is_(None), opportunity.posted_at_kind == "published"),
            opportunity.posted_at,
        )
    )


def effective_posted_at():
    return func.coalesce(source_publication_date(), models.Opportunity.first_seen_at)


def pay_rank_expression():
    """SQL mirror of monthly_inr_equivalent with type-guarded JSON casts."""
    compensation = models.Opportunity.meta["compensation"]
    amounts = [
        case(
            (
                func.jsonb_typeof(compensation[key]) == "number",
                compensation[key].as_numeric(None, None),
            ),
            else_=None,
        )
        for key in ("max", "min")
    ]
    amount = func.coalesce(
        *(
            case(
                (and_(value > 0, value <= Decimal(float_info.max)), cast(value, Float)),
                else_=None,
            )
            for value in amounts
        )
    )
    unpaid = case(
        (
            func.jsonb_typeof(compensation["unpaid"]) == "boolean",
            compensation["unpaid"].as_boolean(),
        ),
        else_=False,
    )
    fx = case(INR_PER_UNIT, value=compensation["currency"].as_string(), else_=None)
    period = compensation["period"].as_string()
    factor = case(PERIOD_TO_MONTH, value=period, else_=None)
    monthly = amount * factor * fx
    return case(
        (unpaid.is_(True), None),
        (
            and_(
                compensation["source"].as_string() == "text",
                amounts[1] > 0,
                amounts[1] <= Decimal(float_info.max),
                amounts[0] <= Decimal(float_info.max),
                amounts[0] > amounts[1] * Decimal(str(MAX_PLAUSIBLE_RANGE_RATIO)),
            ),
            None,
        ),
        # Bound finite but enormous numbers before any float multiplication.
        (
            amount
            > MAX_PLAUSIBLE_MONTHLY_INR
            / min(PERIOD_TO_MONTH.values())
            / min(INR_PER_UNIT.values()),
            None,
        ),
        (and_(period == "hour", amount * fx > MAX_PLAUSIBLE_HOURLY_INR), None),
        (monthly <= MAX_PLAUSIBLE_MONTHLY_INR, monthly),
        else_=None,
    )


def exclude_listing_conflicts(opportunity=models.Opportunity):
    """The trigger keeps this flag, so feeds never read listing JSON to apply it."""
    return opportunity.listing_conflict.is_(False)


def exclude_stale_opportunities(now: datetime | None = None):
    """Retain Binding posting-age exclusion and add source verification aging."""
    return ~stale_expression(now)


# Keep the ix_opportunities_searchable predicate in sync. test_feed_indexes.py checks it.
def exclude_experienced_only_opportunities():
    experienced_only = models.Opportunity.meta[ELIGIBLE_EXPERIENCED_ONLY_META_KEY].as_boolean()
    return experienced_only.is_not(True)


# Keep the ix_opportunities_searchable predicate in sync. test_feed_indexes.py checks it.
def exclude_school_only_opportunities():
    eligibility = models.Opportunity.meta["eligibility"]
    eligibility_is_array = func.jsonb_typeof(eligibility) == "array"
    school_students = eligibility.op("@>")(literal(["School Students"], type_=JSONB))
    if SCHOOL_AUDIENCE_STRICT:
        school_audience = case((eligibility_is_array, school_students), else_=False)
    else:
        school_audience = case(
            (
                eligibility_is_array,
                and_(func.jsonb_array_length(eligibility) == 1, school_students),
            ),
            else_=False,
        )
    return school_audience.is_not(True)


def is_stale_opportunity(opportunity: models.Opportunity, now: datetime | None = None) -> bool:
    """Legacy detail age flag; `freshness` additionally covers verification aging."""
    return is_age_stale(opportunity, as_utc(now or datetime.now(UTC)))


def exclude_closed_competitions():
    """Exclude listings whose closed grace window has elapsed."""
    expired_deadline = and_(
        models.Opportunity.category.in_(["hackathon", "competition", "internship", "scholarship"]),
        models.Opportunity.deadline.is_not(None),
        models.Opportunity.deadline < func.now() - text("interval '14 days'"),
    )
    detected_closed = and_(
        models.Opportunity.closed_at.is_not(None),
        models.Opportunity.closed_at < func.now() - text("interval '14 days'"),
    )
    return or_(expired_deadline, detected_closed).is_not(True)


def deadline_passed():
    return and_(
        models.Opportunity.deadline.is_not(None),
        models.Opportunity.deadline <= func.now(),
    )


def listing_closed():
    return or_(models.Opportunity.closed_at.is_not(None), deadline_passed())


def exclude_closed_now():
    """Keep only listings without a closure signal, regardless of category."""
    return not_(listing_closed())


def open_opportunity_filters(*, require_recent_verification: bool = True) -> list:
    """Return the shared definition of an open, student-facing listing."""
    return [
        models.Opportunity.status == "active",
        exclude_stale_opportunities() if require_recent_verification else ~age_stale_expression(),
        exclude_listing_conflicts(),
        exclude_experienced_only_opportunities(),
        exclude_school_only_opportunities(),
        exclude_closed_now(),
        models.Opportunity.is_hidden.is_not(True),
    ]


def experience_filters(experience: str | None) -> list:
    if experience == "new_grad":
        return [
            models.Opportunity.category == "job",
            func.coalesce(models.Opportunity.title_normalized, "").op("~*")(NEW_GRAD_TITLE_PATTERN),
        ]
    if experience == "early":
        title = func.coalesce(models.Opportunity.title_normalized, "")
        # Skip the title regexes when the rank excludes the listing.
        return [
            case(
                (
                    student_rank_expression() < 2,
                    or_(
                        not_(title.op("~*")(SENIOR_TITLE_PATTERN)),
                        *[title.op("~*")(pattern) for pattern in EARLY_CAREER_TITLE_PATTERNS],
                    ),
                ),
                else_=False,
            )
        ]
    return []


def kind_filters(kind: str | None) -> list:
    if kind == "competitions":
        return [models.Opportunity.category.in_(["hackathon", "competition"])]
    if kind == "roles":
        return [
            or_(
                models.Opportunity.category.in_(["internship", "job"]),
                models.Opportunity.meta["offers_ppi"].as_boolean().is_(True),
                models.Opportunity.meta["offers_ppo"].as_boolean().is_(True),
            )
        ]
    return []


def opportunity_filters(
    category: str | None,
    remote: bool | None,
    company: list[str] | None,
    location: list[str] | None,
    top: int | None,
) -> list:
    filters = []
    if category:
        filters.append(models.Opportunity.category == category)
    if remote is not None:
        filters.append(models.Opportunity.is_remote == remote)
    company_values = [value.strip() for value in (company or []) if value and value.strip()]
    if company_values:
        filters.append(
            models.Opportunity.company.has(
                or_(
                    *[
                        or_(
                            models.Company.slug == value,
                            models.Company.name.ilike(f"%{value}%"),
                        )
                        for value in company_values
                    ]
                )
            )
        )
    location_values = [value.strip() for value in (location or []) if value and value.strip()]
    if location_values:
        filters.append(
            or_(*[models.Opportunity.location.ilike(f"%{value}%") for value in location_values])
        )
    if top is not None:
        filters.append(
            models.Opportunity.company.has(
                or_(
                    and_(
                        models.Company.prestige_rank.is_not(None),
                        models.Company.prestige_rank <= top,
                    ),
                    and_(
                        models.Company.global_rank.is_not(None),
                        models.Company.global_rank <= top,
                    ),
                )
            )
        )

    return filters


def normalize_competition_mode(value: str | None) -> str:
    """Collapse Unstop's dirty mode field to the three UI-safe buckets."""
    if value is None:
        return "unknown"

    normalized = value.strip().casefold()
    if normalized in COMPETITION_MODE_LABELS:
        return normalized
    return "unknown"


def competition_mode_expression():
    mode_value = func.lower(
        func.trim(func.coalesce(models.Opportunity.meta["mode"].as_string(), ""))
    )
    return case(
        (mode_value == "online", "online"),
        (mode_value == "offline", "offline"),
        (mode_value == "hybrid", "hybrid"),
        (models.Opportunity.meta["is_online"].as_boolean().is_(True), "online"),
        (models.Opportunity.meta["is_online"].as_boolean().is_(False), "offline"),
        (and_(models.Opportunity.primary_source == "devpost", mode_value != ""), "offline"),
        (models.Opportunity.is_remote.is_(True), "online"),
        else_="unknown",
    )


def _clean_values(values: list[str] | None) -> list[str]:
    return [value.strip() for value in (values or []) if value and value.strip()]


def _comp_type_values(values: list[str] | None) -> list[str]:
    selected = []
    label_to_key = {
        label.casefold().replace("-", "_").replace(" ", "_"): key
        for key, label in COMP_TYPE_LABELS.items()
    }
    for value in _clean_values(values):
        normalized = value.casefold().replace("-", "_").replace(" ", "_")
        mapped = normalized if normalized in COMP_TYPE_LABELS else label_to_key.get(normalized)
        if mapped and mapped not in selected:
            selected.append(mapped)
    return selected


def _organiser_type_values(values: list[str] | None) -> list[str]:
    selected = []
    for value in _clean_values(values):
        normalized = value.casefold()
        if normalized in ORGANISER_TYPE_LABELS and normalized not in selected:
            selected.append(normalized)
    return selected


def _mode_values(values: list[str] | None) -> list[str]:
    selected = []
    for value in _clean_values(values):
        normalized = normalize_competition_mode(value)
        if normalized != "unknown" and normalized not in selected:
            selected.append(normalized)
    return selected


def competition_open_expression():
    return exclude_closed_now()


def competition_prize_expression():
    prize = models.Opportunity.meta["prize_inr"]
    return case((func.jsonb_typeof(prize) == "number", prize.as_float()), else_=None)


def _prize_min_filter(prize_min: int):
    return competition_prize_expression() >= prize_min


def competition_filters(
    comp_type: list[str] | None,
    registration: str | None,
    deadline_within: int | None,
    organiser_type: list[str] | None,
    mode: list[str] | None,
    prize_min: int | None,
    status: str | None = None,
) -> list:
    filters = []

    requested_comp_types = _clean_values(comp_type)
    if requested_comp_types:
        selected = _comp_type_values(comp_type)
        filters.append(
            models.Opportunity.meta["subtype"].as_string().in_(selected) if selected else false()
        )

    if registration is not None and registration.strip():
        normalized_registration = registration.strip().casefold()
        if normalized_registration == "free":
            filters.append(models.Opportunity.meta["is_paid"].as_boolean().is_(False))
        elif normalized_registration == "paid":
            filters.append(models.Opportunity.meta["is_paid"].as_boolean().is_(True))
        else:
            filters.append(false())

    if deadline_within is not None:
        if deadline_within in DEADLINE_WITHIN_DAYS:
            filters.append(
                and_(
                    models.Opportunity.deadline.is_not(None),
                    not_(deadline_passed()),
                    models.Opportunity.deadline
                    <= func.now() + text(f"interval '{deadline_within} days'"),
                )
            )
        else:
            filters.append(false())

    requested_organiser_types = _clean_values(organiser_type)
    if requested_organiser_types:
        selected = _organiser_type_values(organiser_type)
        if selected:
            organiser_match = models.Opportunity.company.has(
                organiser_type_expression(models.Company.name).in_(selected)
            )
            if "other" in selected:
                organiser_match = or_(models.Opportunity.company_id.is_(None), organiser_match)
            filters.append(organiser_match)
        else:
            filters.append(false())

    requested_modes = _clean_values(mode)
    if requested_modes:
        selected = _mode_values(mode)
        filters.append(competition_mode_expression().in_(selected) if selected else false())

    if prize_min is not None:
        filters.append(_prize_min_filter(prize_min))

    if status == "open":
        filters.append(competition_open_expression())
    elif status == "closed":
        filters.append(not_(competition_open_expression()))

    return filters


# Match exact title words using the title's "simple" GIN index. English stemming
# makes "developer" match "Business Development", and search_tsv includes company
# names. "engineer" is left out so a mechanical role stays out of Software.
ROLE_QUERY_PATTERN = "^(" + "|".join(ROLE_TERMS) + ")$"


COLLECTION_FILTER_PATTERN = "^(summer_2027|paid_remote|machine_learning|open_hackathon)$"


def collection_filters(selection: str | None) -> list:
    """Use indexed terms before checking titles, or use stored source evidence."""
    opportunity = models.Opportunity
    if selection == "summer_2027":
        return [
            opportunity.category == "internship",
            opportunity.search_tsv.op("@@")(func.to_tsquery("english", "summer & 2027")),
            func.left(opportunity.title, 300).op("~*")(
                r"\m(summer[ -]+(of[ -]+|intern(ship)?([ -]+program(me)?)?[ -]+)?2027|2027[ -]+summer)\M"
            ),
        ]
    if selection == "paid_remote":
        compensation = opportunity.meta["compensation"]
        return [
            opportunity.is_remote.is_(True),
            or_(
                opportunity.category == "internship",
                and_(
                    opportunity.category == "job",
                    or_(
                        opportunity.eligibility_facts["stages"]["value"].contains(
                            ["undergraduate"]
                        ),
                        opportunity.eligibility_facts["stages"]["value"].contains(
                            ["recent_graduate"]
                        ),
                        func.left(opportunity.title_normalized, 300).op("~*")(
                            NEW_GRAD_TITLE_PATTERN
                        ),
                    ),
                ),
            ),
            or_(
                compensation.contains({"paid": True}),
                pay_rank_expression().is_not(None),
            ),
        ]
    if selection == "machine_learning":
        return [
            opportunity.category.in_(("internship", "job")),
            opportunity.search_tsv.op("@@")(
                func.to_tsquery("english", "machine <-> learning | ml")
            ),
            func.to_tsvector("simple", func.left(opportunity.title, 300)).op("@@")(
                func.to_tsquery("simple", "machine <-> learning | ml")
            ),
        ]
    if selection == "open_hackathon":
        meta = opportunity.meta
        now_epoch = func.extract("epoch", func.now())

        # The daily crawl can start hours late, so allow 36 hours between sightings.
        sighting_window = 129_600

        def registration_epoch(key):
            return case((func.jsonb_typeof(meta[key]) == "number", meta[key].as_float()))

        return [
            opportunity.category == "hackathon",
            or_(
                and_(
                    opportunity.primary_source == "unstop",
                    registration_epoch("registration_start_epoch") <= now_epoch,
                    registration_epoch("registration_end_epoch") > now_epoch,
                ),
                and_(
                    opportunity.primary_source == "devfolio",
                    registration_epoch("registration_open_observed_epoch")
                    >= now_epoch - sighting_window,
                    opportunity.deadline > func.now(),
                ),
            ),
        ]
    return []


def role_match_expression(role: str):
    terms = ROLE_TERMS.get(role)
    if not terms:
        return false()
    return func.to_tsvector("simple", models.Opportunity.title).op("@@")(
        func.to_tsquery("simple", terms)
    )


def exclude_clearly_senior_jobs():
    return and_(
        func.coalesce(models.Opportunity.category, "") == "job",
        student_rank_expression() == 2,
    ).is_not(True)


def followed_company_match():
    """Match followed-company domains and apply the clearly senior job rule."""
    return and_(
        exclude_clearly_senior_jobs(),
        or_(
            func.cardinality(models.DreamCompany.roles) == 0,
            *[
                and_(models.DreamCompany.roles.any(role), role_match_expression(role))
                for role in ROLE_TERMS
            ],
        ),
    )


def role_signal_filters(
    paid: bool | None = None,
    min_stipend: int | None = None,
    part_time: bool | None = None,
    max_duration: int | None = None,
    job_offer: bool | None = None,
    posted_within: int | None = None,
    role: str | None = None,
) -> list:
    filters = []
    meta = models.Opportunity.meta
    compensation = meta["compensation"]
    # CASE must return a non-null boolean: NOT(NULL) would otherwise discard
    # listings with missing metadata when paid=false. Guard numeric casts too.
    is_paid = case(
        (
            func.jsonb_typeof(compensation) == "object",
            compensation["unpaid"].as_boolean().is_not(True),
        ),
        else_=False,
    )
    if paid is not None:
        filters.append(is_paid if paid else not_(is_paid))
    if min_stipend is not None:
        maximum = case(
            (
                func.jsonb_typeof(compensation["max"]) == "number",
                compensation["max"].as_float(),
            ),
            else_=None,
        )
        filters.append(
            and_(
                compensation["currency"].as_string() == "INR",
                or_(
                    and_(compensation["period"].as_string() == "month", maximum >= min_stipend),
                    and_(compensation["period"].as_string() == "year", maximum / 12 >= min_stipend),
                ),
            )
        )
    if part_time is True:
        filters.append(
            or_(
                meta["part_time"].as_boolean().is_(True),
                meta["timing"].as_string() == "part_time",
            )
        )
    if max_duration is not None:
        duration = case(
            (
                func.jsonb_typeof(meta["duration_months"]) == "number",
                meta["duration_months"].as_float(),
            ),
            else_=None,
        )
        filters.append(duration <= max_duration)
    if job_offer is True:
        filters.append(
            or_(
                meta["job_offer"].as_boolean().is_(True),
                meta["offers_ppo"].as_boolean().is_(True),
            )
        )
    if posted_within is not None:
        if posted_within not in (1, 3, 7, 30):
            raise HTTPException(status_code=422, detail="posted_within must be 1, 3, 7 or 30")
        filters.append(effective_posted_at() >= func.now() - timedelta(days=posted_within))
    if role is not None:
        filters.append(role_match_expression(role))
    return filters


def location_scope_filters(
    scope: str | None,
    country: str | None,
    include_remote_abroad: bool = False,
) -> list:
    """Unknown remote restrictions stay visible, never labelled worldwide.

    Abroad retains the old physical-country rule, except remote rows explicitly
    covering the reader's country (including regions) are domestic-eligible.
    Unknown regions can therefore still appear in both scopes.
    """
    country_upper = country.strip().upper() if country else ""
    if scope not in {"domestic", "abroad"} or not re.fullmatch(r"[A-Z]{2}", country_upper):
        return []
    opportunity = models.Opportunity
    value = opportunity.eligibility_facts["remote_regions"]["value"]
    stated = (func.jsonb_typeof(value) == "array").is_(True)
    covers = value.has_any(postgresql.array(regions_for_country(country_upper))).is_(True)
    remote_allowed = and_(opportunity.is_remote.is_(True), or_(not_(stated), covers))
    if scope == "domestic":
        return [
            or_(
                opportunity.country == country_upper,
                (
                    remote_allowed
                    if include_remote_abroad
                    else and_(opportunity.country.is_(None), remote_allowed)
                ),
            )
        ]
    return [
        and_(
            or_(
                and_(opportunity.country.is_not(None), opportunity.country != country_upper),
                and_(opportunity.is_remote.is_(True), opportunity.country.is_(None)),
            ),
            not_(and_(opportunity.is_remote.is_(True), stated, covers)),
        )
    ]


def visa_filters(visa: str | None = None, country: str | None = None) -> list:
    """Opt-in only: discard stated conflicts, retain every unknown dimension."""
    if visa is None:
        return []
    if visa != "needs":
        raise HTTPException(422, "Invalid visa filter")
    facts = models.Opportunity.eligibility_facts
    filters = [facts["visa_sponsorship"]["value"].as_boolean().is_not(False)]
    if country:
        # Any already-required foreign authorization is a conflict. An empty
        # array explicitly means country unclear, so is retained like unknown.
        authorization = facts["work_authorization"]["value"]
        stated = (func.jsonb_typeof(authorization) == "array").is_(True)
        foreign = authorization.contained_by([country.strip().upper()]).is_(False)
        filters.append(not_(and_(stated, foreign)))
    return filters


def stated_eligibility_overlap(key: str, requested: list):
    value = models.Opportunity.eligibility_facts[key]["keys" if key == "campuses" else "value"]
    stated = case(
        (func.jsonb_typeof(value) == "array", func.jsonb_array_length(value) > 0),
        else_=False,
    )
    matches = or_(*(value.contains([item]) for item in requested)).is_(True)
    return stated, matches


def eligibility_filters(
    grad_year: int | None = None,
    stage: list[str] | None = None,
    eligibility_stated: bool = False,
    *,
    degree: str | None = None,
    campus: str | None = None,
    work_authorization: list[str] | None = None,
) -> list:
    """Missing facts are retained unless the reader explicitly requires evidence."""
    from core.eligibility_facts import DEGREE_LEVELS, STAGES, campus_key

    if grad_year is not None and not 2015 <= grad_year <= 2035:
        raise HTTPException(422, "grad_year must be between 2015 and 2035")
    # Accept repeated query parameters and comma-separated stage values.
    stages = sorted(
        {part.strip() for value in (stage or []) for part in value.split(",") if part.strip()}
    )
    if any(value not in STAGES for value in stages):
        raise HTTPException(422, "Invalid stage")
    filters = []
    if degree and degree not in DEGREE_LEVELS:
        raise HTTPException(422, "Invalid degree")
    countries = [value.strip().upper() for value in (work_authorization or [])]
    if any(not re.fullmatch(r"[A-Z]{2}", value) for value in countries):
        raise HTTPException(422, "Invalid work authorization country")
    for key, requested in (
        ("grad_years", [grad_year] if grad_year is not None else []),
        ("stages", stages),
        ("degree_levels", [degree] if degree else []),
        ("campuses", [campus_key(campus)] if campus and campus.strip() else []),
        ("work_authorization", countries),
    ):
        if not requested:
            continue
        stated, matches = stated_eligibility_overlap(key, requested)
        filters.append(and_(stated, matches) if eligibility_stated else or_(not_(stated), matches))
    return filters


def saved_search_base_filters(params: dict, *, now: datetime | None = None) -> list:
    """Build the feed/search filters represented by stored saved-search params.

    Saved searches persist only the shared, non-pagination filters. Full-text
    matching and the alert window are intentionally added by the caller.
    """

    category = params.get("category")
    kind = params.get("kind")
    remote = params.get("remote")
    scope = params.get("scope")
    country = params.get("country")
    source = params.get("source")
    experience = params.get("experience")

    base_filters = [
        models.Opportunity.status == "active",
        exclude_stale_opportunities(now),
        exclude_listing_conflicts(),
        exclude_experienced_only_opportunities(),
        exclude_school_only_opportunities(),
        exclude_closed_competitions() if params.get("status") == "closed" else exclude_closed_now(),
        *opportunity_filters(category, remote, None, params.get("location"), None),
        *experience_filters(experience),
        *eligibility_filters(
            params.get("grad_year"),
            params.get("stage"),
            params.get("eligibility_stated", False),
            degree=params.get("degree"),
            campus=params.get("campus"),
            work_authorization=params.get("work_authorization"),
        ),
        *location_scope_filters(scope, country, False),
        *visa_filters(params.get("visa"), country),
    ]
    base_filters.extend(
        role_signal_filters(
            paid=params.get("paid"),
            min_stipend=params.get("min_stipend"),
            part_time=params.get("part_time"),
            max_duration=params.get("max_duration"),
            job_offer=params.get("job_offer"),
            role=params.get("role"),
        )
    )
    base_filters.extend(
        competition_filters(
            params.get("comp_type"),
            params.get("registration"),
            params.get("deadline_within"),
            params.get("organiser_type"),
            params.get("mode"),
            params.get("prize_min"),
            params.get("status"),
        )
    )
    base_filters.extend(kind_filters(kind))
    if source is not None:
        base_filters.append(models.Opportunity.primary_source.in_(SOURCE_GROUPS[source]))

    return base_filters
