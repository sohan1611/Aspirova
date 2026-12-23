"""Shared ORM load profiles for opportunity read endpoints."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Load, Session, joinedload, load_only

from core import models

OPPORTUNITY_LIST_COLUMNS = (
    models.Opportunity.id,
    models.Opportunity.company_id,
    models.Opportunity.slug,
    models.Opportunity.title,
    models.Opportunity.category,
    models.Opportunity.primary_source,
    models.Opportunity.location,
    models.Opportunity.country,
    models.Opportunity.is_remote,
    models.Opportunity.posted_at,
    models.Opportunity.posted_at_kind,
    models.Opportunity.deadline,
    models.Opportunity.closed_at,
    models.Opportunity.meta,
    models.Opportunity.eligibility_facts,
    models.Opportunity.listing_quality,
    models.Opportunity.destination_facts,
    models.Opportunity.status,
    models.Opportunity.summary,
    models.Opportunity.deadline_confidence,
    models.Opportunity.is_hidden,
    models.Opportunity.last_seen_at,
    models.Opportunity.first_seen_at,
)


def opportunity_list_load_options() -> tuple[Load, ...]:
    return (
        joinedload(models.Opportunity.company),
        load_only(*OPPORTUNITY_LIST_COLUMNS),
    )


def load_opportunity_page(db: Session, ids: Sequence[int]) -> list[models.Opportunity]:
    """Load opportunities in the supplied order, skipping missing ids."""
    if not ids:
        return []
    opportunities = db.scalars(
        select(models.Opportunity)
        .options(*opportunity_list_load_options())
        .where(models.Opportunity.id.in_(ids))
    ).all()
    by_id = {opportunity.id: opportunity for opportunity in opportunities}
    return [by_id[id_] for id_ in ids if id_ in by_id]
