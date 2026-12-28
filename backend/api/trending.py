"""Lightweight cumulative opportunity view tracking and discovery."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api.deps import get_db
from core.opportunity_filters import (
    exclude_closed_now,
    exclude_experienced_only_opportunities,
    exclude_school_only_opportunities,
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    experience_filters,
)
from api.middleware import client_ip
from api.landing import famous_company_filter, landing_rows
from api.opportunity_loading import opportunity_list_load_options
from api.schemas import OpportunityListItem, TrendingResponse
from core import models
from core.config import get_settings
from core.funnel import CollectionSlug, Source, increment
from core.ratelimit import check_rate_limit
from core.redis_client import get_redis

TRENDING_MIN_VIEWS = 3
TRENDING_DEFAULT_LIMIT = 8
TRENDING_MAX_LIMIT = 24
# The site sends one view per listing per visit, but nothing makes other clients
# do that, and /trending ranks by this number. Several students can share one
# campus address, so an address gets a few views an hour, not one.
VIEWS_PER_LISTING_PER_HOUR = 5

router = APIRouter()


async def enforce_view_rate_limit(request: Request) -> None:
    settings = get_settings()
    result = await check_rate_limit(
        get_redis(),
        bucket="opportunity_view",
        identifier=client_ip(request),
        max_requests=settings.rate_limit_ip_view_per_minute,
        window_seconds=60,
    )
    if not result.allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests",
            headers={"Retry-After": str(result.retry_after_seconds)},
        )


async def view_counts(request: Request, slug: str) -> bool:
    result = await check_rate_limit(
        get_redis(),
        bucket="opportunity_view_repeat",
        # The slug is whatever the caller sent, so bound what is kept in memory.
        identifier=f"{client_ip(request)}:{slug[:200]}",
        max_requests=VIEWS_PER_LISTING_PER_HOUR,
        window_seconds=3600,
    )
    return result.allowed


@router.post(
    "/opportunities/{slug}/view",
    dependencies=[Depends(enforce_view_rate_limit)],
)
def record_opportunity_view(
    slug: str, db: Session = Depends(get_db), counts: bool = Depends(view_counts)
) -> dict[str, bool]:
    if not counts:
        return {"ok": True}
    try:
        opportunity_id = db.scalar(
            select(models.Opportunity.id).where(models.Opportunity.slug == slug)
        )
        if opportunity_id is None:
            raise HTTPException(status_code=404, detail="Opportunity not found")

        statement = insert(models.OpportunityViewCount).values(
            opportunity_id=opportunity_id,
            views=1,
            updated_at=func.now(),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[models.OpportunityViewCount.opportunity_id],
            set_={
                "views": models.OpportunityViewCount.views + 1,
                "updated_at": func.now(),
            },
        )
        db.execute(statement)
        db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError:
        # A counter outage must not affect a visitor opening an opportunity.
        db.rollback()

    return {"ok": True}


@router.post(
    "/opportunities/{slug}/actions/{action}",
    dependencies=[Depends(enforce_view_rate_limit)],
)
def record_opportunity_action(
    slug: str,
    action: str = Path(pattern="^(apply|gate)$"),
    db: Session = Depends(get_db),
    source: Source | None = None,
    origin: CollectionSlug | None = None,
    request: Request = None,
) -> dict[str, bool]:
    try:
        opportunity_id = db.scalar(
            select(models.Opportunity.id).where(models.Opportunity.slug == slug)
        )
        if opportunity_id is None:
            raise HTTPException(status_code=404, detail="Opportunity not found")

        statement = insert(models.OpportunityActionCount).values(
            opportunity_id=opportunity_id,
            action=action,
            day=datetime.now(UTC).date(),
            count=1,
            updated_at=func.now(),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[
                models.OpportunityActionCount.opportunity_id,
                models.OpportunityActionCount.action,
                models.OpportunityActionCount.day,
            ],
            set_={"count": models.OpportunityActionCount.count + 1, "updated_at": func.now()},
        )
        db.execute(statement)
        db.commit()
        track = request is None or (
            request.headers.get("DNT") != "1" and request.headers.get("Sec-GPC") != "1"
        )
        if track and (source is not None or (action == "apply" and origin is not None)):
            if source is not None:
                increment(db, "source_click" if action == "apply" else "gate", source)
            if action == "apply" and origin is not None:
                increment(db, "collection_source_click", origin)
            db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError:
        # A counter outage must not affect a visitor applying.
        db.rollback()

    return {"ok": True}


@router.get("/trending", response_model=TrendingResponse)
def get_trending(
    limit: int = Query(TRENDING_DEFAULT_LIMIT),
    prefer_logos: bool = Query(False),
    db: Session = Depends(get_db),
) -> TrendingResponse:
    bounded_limit = max(1, min(limit, TRENDING_MAX_LIMIT))
    roles_filter = or_(
        models.Opportunity.category.in_(["internship", "job"]),
        models.Opportunity.meta["offers_ppi"].as_boolean().is_(True),
        models.Opportunity.meta["offers_ppo"].as_boolean().is_(True),
    )
    query = (
        select(models.Opportunity)
        .join(
            models.OpportunityViewCount,
            models.OpportunityViewCount.opportunity_id == models.Opportunity.id,
        )
        .options(*opportunity_list_load_options())
        .where(
            models.Opportunity.status == "active",
            exclude_stale_opportunities(),
            exclude_listing_conflicts(),
            exclude_experienced_only_opportunities(),
            exclude_school_only_opportunities(),
            exclude_closed_now(),
            roles_filter,
            *experience_filters("early"),
            models.OpportunityViewCount.views >= TRENDING_MIN_VIEWS,
        )
    )
    if prefer_logos:
        query = query.where(models.Opportunity.company.has(models.Company.logo_url.is_not(None)))
    ordering = [models.OpportunityViewCount.views.desc(), models.Opportunity.id.desc()]
    query = query.order_by(*ordering)
    if prefer_logos:
        rows = landing_rows(
            db,
            query,
            models.Opportunity.company.has(famous_company_filter()),
            bounded_limit,
            listing_order=ordering,
        )
        opportunities = [row.Opportunity for row in rows]
    else:
        opportunities = db.execute(query.limit(bounded_limit)).unique().scalars().all()
    return TrendingResponse(items=[OpportunityListItem.from_model(row) for row in opportunities])
