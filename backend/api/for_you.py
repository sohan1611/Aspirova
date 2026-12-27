"""GET /for-you - lightweight interest-based ranking over the existing FTS index.

This is intentionally a query-time personalization layer: interest selections
remain client-side, while Postgres' existing ``search_tsv`` and ``ts_rank``
provide a fast, shared ranking primitive without adding per-user state or AI.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from api.deps import get_db
from core.opportunity_filters import (
    exclude_closed_now,
    exclude_experienced_only_opportunities,
    exclude_school_only_opportunities,
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    location_scope_filters,
)
from api.opportunity_loading import load_opportunity_page
from api.schemas import FeedResponse, OpportunityListItem
from core import models
from core.interest_ranking import rank_profile_query

router = APIRouter()


# These legacy field keys remain supported for backwards compatibility.
# Multi-word entries are deliberately passed through websearch_to_tsquery,
# rather than assembled with to_tsquery syntax, so this stays safe if the
# curated terms evolve.
FIELD_KEYWORDS: dict[str, list[str]] = {
    "software": [
        "software",
        "engineer",
        "developer",
        "backend",
        "frontend",
        "full stack",
        "sde",
        "web development",
    ],
    "data_ai": [
        "data",
        "machine learning",
        "ml",
        "analytics",
        "data scientist",
        "deep learning",
        "artificial intelligence",
        "ai",
    ],
    "product_design": [
        "product manager",
        "product",
        "ux",
        "ui",
        "designer",
        "user experience",
        "user interface",
        "design",
    ],
    "marketing": [
        "marketing",
        "growth",
        "seo",
        "social media",
        "brand",
        "digital marketing",
        "content marketing",
    ],
    "finance": [
        "finance",
        "investment",
        "consulting",
        "analyst",
        "accounting",
        "financial",
        "valuation",
    ],
    "business_ops": [
        "operations",
        "business",
        "strategy",
        "program manager",
        "project manager",
        "business analyst",
        "partnerships",
    ],
    "research": [
        "research",
        "phd",
        "fellowship",
        "scientist",
        "lab",
        "researcher",
        "academic",
    ],
    "hardware": [
        "hardware",
        "electronics",
        "embedded",
        "vlsi",
        "mechanical",
        "electrical",
        "firmware",
    ],
    "content_media": [
        "content",
        "writer",
        "media",
        "video",
        "editor",
        "journalism",
        "creative",
    ],
    "other": [],
}

VALID_CATEGORIES = frozenset({"internship", "job", "hackathon", "competition", "scholarship"})
MAX_SELECTED_SKILLS = 30
MAX_SELECTED_TERMS = 30


def _selected_keywords(fields: str | None) -> list[str]:
    """Expand known CSV field keys into a stable, de-duplicated keyword list."""
    keywords: list[str] = []
    seen: set[str] = set()
    for field in (fields or "").split(","):
        for keyword in FIELD_KEYWORDS.get(field.strip().lower(), []):
            if keyword not in seen:
                keywords.append(keyword)
                seen.add(keyword)
    return keywords


def _selected_terms(terms: str | None) -> list[str]:
    """Parse CSV search terms supplied by the field-profile feed."""
    selected = [term.strip() for term in (terms or "").split(",") if term.strip()]
    return selected[:MAX_SELECTED_TERMS]


def _selected_skills(skills: str | None) -> list[str]:
    """Parse user skill names from CSV while preserving first-seen casing."""
    selected: list[str] = []
    seen: set[str] = set()
    for skill in (skills or "").split(","):
        normalized = skill.strip()
        if not normalized:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        selected.append(normalized)
        seen.add(key)
        if len(selected) == MAX_SELECTED_SKILLS:
            break
    return selected


def _selected_categories(categories: str | None) -> list[str]:
    """Parse the CSV category parameter while retaining FastAPI's 422 contract."""
    selected: list[str] = []
    for category in (categories or "").split(","):
        normalized = category.strip().lower()
        if not normalized:
            continue
        if normalized not in VALID_CATEGORIES:
            raise HTTPException(status_code=422, detail="Invalid category")
        if normalized not in selected:
            selected.append(normalized)
    return selected


@router.get("/for-you", response_model=FeedResponse)
def get_for_you(
    fields: str | None = Query(None, max_length=500),
    terms: str | None = Query(None, max_length=500),
    skills: str | None = Query(None, max_length=1000),
    categories: str | None = Query(None, max_length=200),
    country: str | None = Query(None, min_length=2, max_length=2),
    scope: str | None = Query(None, pattern="^(abroad|domestic|both)$"),
    page: int = Query(1, ge=1, le=1_000),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> FeedResponse:
    selected_categories = _selected_categories(categories)
    user_skills = _selected_skills(skills)
    base_filters = [
        models.Opportunity.status == "active",
        exclude_stale_opportunities(),
        exclude_listing_conflicts(),
        exclude_experienced_only_opportunities(),
        exclude_school_only_opportunities(),
        exclude_closed_now(),
        *location_scope_filters(scope, country),
    ]
    if selected_categories:
        base_filters.append(models.Opportunity.category.in_(selected_categories))
    else:
        # The landing feed defaults to roles; preserve that scope when users
        # have not selected a category for their personalized view.
        base_filters.append(
            or_(
                models.Opportunity.category.in_(["internship", "job"]),
                models.Opportunity.meta["offers_ppi"].as_boolean().is_(True),
                models.Opportunity.meta["offers_ppo"].as_boolean().is_(True),
            )
        )

    # A supplied terms parameter represents the richer field profile. Its
    # presence intentionally takes precedence over legacy fields, even when
    # CSV cleanup leaves no usable terms.
    keywords = _selected_terms(terms) if terms is not None else _selected_keywords(fields)
    total_count = func.count().over().label("total_count")
    query = select(models.Opportunity.id, total_count).where(*base_filters)

    query = rank_profile_query(query, keywords, user_skills)

    rows = db.execute(query.offset((page - 1) * limit).limit(limit)).all()
    opportunities = load_opportunity_page(db, [row.id for row in rows])
    items = [OpportunityListItem.from_model(opportunity) for opportunity in opportunities]
    total = rows[0].total_count if rows else 0
    return FeedResponse(items=items, total=total, page=page, limit=limit)
