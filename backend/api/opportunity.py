"""GET /opportunity/{slug} - the SSR-able detail endpoint (Doc 01 sec 11
HANDOFF: every opportunity needs a clean, indexable detail view)."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, or_, select, union_all
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session, joinedload, undefer

from api.deps import get_db
from core.similar_opportunities import rank_similar, similar_domains
from core.opportunity_filters import (
    exclude_closed_now,
    exclude_experienced_only_opportunities,
    exclude_listing_conflicts,
    exclude_school_only_opportunities,
    exclude_stale_opportunities,
    is_stale_opportunity,
    role_match_expression,
)
from api.opportunity_loading import opportunity_list_load_options
from api.schemas import OpportunityDetail, OpportunityListItem, ReopenEstimateSchema
from core import models
from pipeline.reopen import reopen_estimate

router = APIRouter()


SIMILAR_POOL_SIZE = 32


@router.get("/opportunity/{slug}/similar", response_model=list[OpportunityListItem])
def get_similar_opportunities(
    slug: str,
    limit: int = Query(6, ge=1, le=12),
    db: Session = Depends(get_db),
) -> list[OpportunityListItem]:
    opportunity = models.Opportunity
    load = (
        *opportunity_list_load_options(),
        undefer(opportunity.skills),
        undefer(opportunity.description_raw),
        undefer(opportunity.apply_url),
    )
    target = db.scalar(select(opportunity).options(*load).where(opportunity.slug == slug))
    if target is None:
        raise HTTPException(status_code=404, detail="Opportunity not found")

    conditions = []
    if target.company_id is not None:
        conditions.append(opportunity.company_id == target.company_id)
    skills = [skill for skill in (target.skills or []) if isinstance(skill, str)][:32]
    if skills:
        conditions.append(opportunity.skills.has_any(array(skills)))
    domains = sorted(similar_domains(target.title))
    if domains:
        conditions.append(or_(*(role_match_expression(domain) for domain in domains)))
    if target.category and target.country:
        conditions.append(
            and_(opportunity.category == target.category, opportunity.country == target.country)
        )
    if not conditions:
        return []

    now = datetime.now(UTC)
    filters = [
        opportunity.status == "active",
        exclude_stale_opportunities(now),
        exclude_listing_conflicts(),
        exclude_experienced_only_opportunities(),
        exclude_school_only_opportunities(),
        exclude_closed_now(),
        opportunity.id != target.id,
    ]
    pools = [
        select(opportunity.id)
        .where(*filters, condition)
        .order_by(opportunity.last_seen_at.desc(), opportunity.id.desc())
        .limit(SIMILAR_POOL_SIZE)
        for condition in conditions
    ]
    ids = union_all(*pools).subquery()
    candidates = db.scalars(
        select(opportunity).options(*load).where(opportunity.id.in_(select(ids.c.id)))
    ).all()
    return [
        OpportunityListItem.from_model(row).model_copy(update={"similar_fallback": broader or None})
        for row, broader in rank_similar(target, candidates, now=now, limit=limit)
    ]


@router.get("/opportunity/{slug}", response_model=OpportunityDetail)
def get_opportunity(slug: str, db: Session = Depends(get_db)) -> OpportunityDetail:
    opportunity = db.scalar(
        select(models.Opportunity)
        .options(joinedload(models.Opportunity.company))
        .where(models.Opportunity.slug == slug)
    )
    if opportunity is None:
        raise HTTPException(status_code=404, detail="Opportunity not found")

    estimate = reopen_estimate(db, opportunity)
    estimate_schema = None
    if estimate is not None:
        estimate_schema = ReopenEstimateSchema(
            window=estimate.window,
            basis=estimate.basis,
            note=estimate.note,
        )
    now = datetime.now(UTC)
    return OpportunityDetail.from_model(
        opportunity,
        reopen_estimate=estimate_schema,
        is_stale=is_stale_opportunity(opportunity, now),
        now=now,
    )
