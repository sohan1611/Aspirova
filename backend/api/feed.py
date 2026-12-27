"""GET /feed - the main browse surface. No AI/heavy work on this hot path
(Doc 02 sec 3 hard rule) - just indexed Postgres queries.

Ordinary pages rank ids and compute window counts before loading page items.
The home landing selection ranks narrow candidates once and aggregates exact counts.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Date, case, cast, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from api.deps import get_db
from core.opportunity_filters import (
    COLLECTION_FILTER_PATTERN,
    ROLE_QUERY_PATTERN,
    collection_filters,
    SOURCE_GROUPS,
    competition_filters,
    competition_prize_expression,
    effective_posted_at,
    exclude_closed_competitions,
    exclude_closed_now,
    exclude_experienced_only_opportunities,
    exclude_school_only_opportunities,
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    experience_filters,
    eligibility_filters,
    visa_filters,
    kind_filters,
    listing_closed,
    location_scope_filters,
    opportunity_filters,
    pay_rank_expression,
    preferred_country_rank,
    role_signal_filters,
    student_rank_expression,
)
from api.opportunity_loading import load_opportunity_page
from api.landing import landing_feed_rows
from api.schemas import FeedResponse, FilterValue, OpportunityListItem
from core import models

router = APIRouter()


def _feed_filters(
    *,
    category: str | None,
    kind: str | None,
    remote: bool | None,
    company: list[str] | None,
    location: list[str] | None,
    scope: str | None,
    country: str | None,
    remote_abroad: bool,
    source: str | None,
    experience: str | None,
    grad_year: int | None,
    stage: list[str] | None,
    degree: str | None = None,
    campus: str | None = None,
    work_authorization: list[str] | None = None,
    eligibility_stated: bool,
    visa: str | None,
    comp_type: list[str] | None,
    registration: str | None,
    deadline_within: int | None,
    organiser_type: list[str] | None,
    mode: list[str] | None,
    prize_min: int | None,
    status: str | None,
    deadline_confidence: str | None,
    paid: bool | None,
    min_stipend: int | None,
    part_time: bool | None,
    max_duration: int | None,
    job_offer: bool | None,
    posted_within: int | None,
    role: str | None,
    top: int | None,
    collection_filter: str | None = None,
) -> list[ColumnElement[bool]]:
    """Visibility rules every listing must pass, then each filter the reader asked for."""
    base_filters = [
        models.Opportunity.status == "active",
        exclude_stale_opportunities(),
        exclude_listing_conflicts(),
        exclude_experienced_only_opportunities(),
        exclude_school_only_opportunities(),
        exclude_closed_competitions() if status == "closed" else exclude_closed_now(),
        *opportunity_filters(category, remote, company, location, top),
        *experience_filters(experience),
        *eligibility_filters(
            grad_year,
            stage,
            eligibility_stated,
            degree=degree,
            campus=campus,
            work_authorization=work_authorization,
        ),
        *visa_filters(visa, country),
        *role_signal_filters(
            paid, min_stipend, part_time, max_duration, job_offer, posted_within, role
        ),
        *location_scope_filters(scope, country, remote_abroad),
        *competition_filters(
            comp_type,
            registration,
            deadline_within,
            organiser_type,
            mode,
            prize_min,
            status,
        ),
    ]
    base_filters.extend(kind_filters(kind))
    base_filters.extend(collection_filters(collection_filter))
    if deadline_confidence is not None:
        base_filters.extend(
            [
                models.Opportunity.deadline_confidence == deadline_confidence,
                models.Opportunity.deadline.is_not(None),
                models.Opportunity.is_hidden.is_not(True),
                models.Opportunity.meta["safety"].astext.is_(None),
            ]
        )
    if source is not None:
        base_filters.append(models.Opportunity.primary_source.in_(SOURCE_GROUPS[source]))
    return base_filters


def _has_filters(
    *, kind: str | None, remote_abroad: bool, eligibility_stated: bool, **optional: object
) -> bool:
    """Whether the reader narrowed the feed; browsing kind=roles does not count."""
    return (
        remote_abroad
        or eligibility_stated
        or kind not in {None, "roles"}
        or any(value is not None for value in optional.values())
    )


def _source_rank(
    sort: str, posted_at: ColumnElement, posted_day: ColumnElement
) -> ColumnElement[int] | None:
    """Position within its source, to interleave sources; None for sorts that ignore it."""
    if sort in {"deadline", "prize", "pay"}:
        return None
    partition_by = [func.coalesce(models.Opportunity.primary_source, "")]
    source_posted_at = models.Opportunity.last_seen_at
    if sort == "recent":
        partition_by.append(posted_day)
        source_posted_at = posted_at
    return (
        func.row_number()
        .over(
            partition_by=partition_by,
            order_by=[
                source_posted_at.desc(),
                models.Opportunity.id.desc(),
            ],
        )
        .label("source_rank")
    )


def _feed_ordering(
    *,
    sort: str,
    kind: str | None,
    prefer_country: str | None,
    student_first: bool,
    is_closed: ColumnElement[int],
    posted_at: ColumnElement,
    posted_day: ColumnElement,
    source_rank: ColumnElement[int] | None,
) -> list[ColumnElement]:
    """ORDER BY for the chosen sort: open listings first, every sort ending in id."""
    # id is a required tie-breaker, not cosmetic: many rows share the exact
    # same last_seen_at (same crawl batch) or deadline (often null), and
    # Postgres gives no ordering guarantee among tied rows across separate
    # paginated queries - confirmed live, page 1 and page 2 returned
    # overlapping rows without this.
    ordering = [is_closed.asc()]
    if kind == "roles" and sort != "prize":
        roles_first = case(
            (models.Opportunity.category.in_(["internship", "job"]), 0),
            else_=1,
        )
        ordering.append(roles_first.asc())

    if prefer_country is not None and sort in {"student", "recent"}:
        ordering.append(preferred_country_rank(prefer_country).asc())

    student_rank = student_rank_expression()

    if sort == "pay":
        pay_rank = pay_rank_expression()
        if student_first:
            ordering.extend([case((pay_rank.is_(None), 1), else_=0).asc(), student_rank.asc()])
        ordering.extend(
            [
                pay_rank.desc().nullslast(),
                posted_at.desc(),
                models.Opportunity.id.desc(),
            ]
        )
    elif sort == "prize":
        ordering.extend(
            [
                competition_prize_expression().desc().nullslast(),
                models.Opportunity.deadline.asc().nullslast(),
                models.Opportunity.id.asc(),
            ]
        )
    elif sort == "deadline":
        open_deadline = case(
            (is_closed == 0, models.Opportunity.deadline),
            else_=None,
        )
        if student_first:
            ordering.extend([case((open_deadline.is_(None), 1), else_=0).asc(), student_rank.asc()])
        ordering.extend(
            [
                open_deadline.asc().nullslast(),
                models.Opportunity.deadline.desc().nullslast(),
                models.Opportunity.id.asc(),
            ]
        )
    elif sort == "student":
        ordering.extend(
            [
                student_rank.asc(),
                # Preserve the legacy internship-category preference when a job
                # also has explicit intern text and therefore shares rank zero.
                case((models.Opportunity.category == "internship", 0), else_=1).asc(),
                source_rank.asc(),
                models.Opportunity.last_seen_at.desc(),
                models.Opportunity.id.desc(),
            ]
        )
    else:
        if student_first:
            ordering.append(student_rank.asc())
        ordering.extend(
            [
                posted_day.desc(),
                source_rank.asc(),
                posted_at.desc(),
                models.Opportunity.id.desc(),
            ]
        )
    return ordering


@router.get("/feed", response_model=FeedResponse)
def get_feed(
    category: str | None = Query(
        None, pattern="^(internship|job|hackathon|competition|scholarship)$"
    ),
    kind: str | None = Query(None, pattern="^(roles|competitions)$"),
    remote: bool | None = Query(None),
    company: list[FilterValue] | None = Query(None, max_length=50),
    location: list[FilterValue] | None = Query(None, max_length=50),
    scope: str | None = Query(None, pattern="^(abroad|domestic|both)$"),
    country: str | None = Query(None, min_length=2, max_length=2),
    remote_abroad: bool = Query(False),
    prefer_country: str | None = Query(None, pattern="^[A-Za-z]{2}$"),
    source: str | None = Query(None, pattern="^(direct|unstop|remoteok|devpost)$"),
    experience: str | None = Query(None, pattern="^(early|new_grad)$"),
    grad_year: int | None = Query(None, ge=2015, le=2035),
    stage: list[FilterValue] | None = Query(None, max_length=50),
    degree: str | None = Query(None, pattern="^(diploma|bachelor|master|doctorate)$"),
    campus: str | None = Query(None, max_length=120),
    work_authorization: list[FilterValue] | None = Query(None, max_length=12),
    eligibility_stated: bool = Query(False),
    visa: str | None = Query(None, pattern="^needs$"),
    comp_type: list[FilterValue] | None = Query(None, max_length=50),
    registration: str | None = Query(None, max_length=64),
    deadline_within: int | None = Query(None),
    organiser_type: list[FilterValue] | None = Query(None, max_length=50),
    mode: list[FilterValue] | None = Query(None, max_length=50),
    prize_min: int | None = Query(None, ge=0),
    status: str | None = Query(None, pattern="^(open|closed)$"),
    deadline_confidence: str | None = Query(None, pattern="^explicit$"),
    paid: bool | None = Query(None),
    min_stipend: int | None = Query(None, ge=0),
    part_time: bool | None = Query(None),
    max_duration: int | None = Query(None, ge=1, le=24),
    job_offer: bool | None = Query(None),
    posted_within: int | None = Query(None),
    role: str | None = Query(None, pattern=ROLE_QUERY_PATTERN),
    top: int | None = Query(None, gt=0),
    sort: str = Query("student", pattern="^(recent|deadline|student|prize|pay)$"),
    students: bool | None = Query(None),
    prefer_logos: bool = Query(False),
    page: int = Query(1, ge=1, le=10_000),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    collection_filter: str | None = Query(None, pattern=COLLECTION_FILTER_PATTERN),
) -> FeedResponse:
    student_first = students if students is not None else sort == "student"
    # Listed once, so a filter cannot be applied yet missed by the landing check.
    filters = dict(
        category=category,
        kind=kind,
        remote=remote,
        company=company,
        location=location,
        scope=scope,
        country=country,
        remote_abroad=remote_abroad,
        source=source,
        experience=experience,
        grad_year=grad_year,
        stage=stage,
        degree=degree,
        campus=campus,
        work_authorization=work_authorization,
        eligibility_stated=eligibility_stated,
        visa=visa,
        comp_type=comp_type,
        registration=registration,
        deadline_within=deadline_within,
        organiser_type=organiser_type,
        mode=mode,
        prize_min=prize_min,
        status=status,
        deadline_confidence=deadline_confidence,
        paid=paid,
        min_stipend=min_stipend,
        part_time=part_time,
        max_duration=max_duration,
        job_offer=job_offer,
        posted_within=posted_within,
        role=role,
        top=top,
        collection_filter=collection_filter if isinstance(collection_filter, str) else None,
    )
    base_filters = _feed_filters(**filters)

    is_closed = case((listing_closed(), 1), else_=0)
    total_count = func.count().over().label("total_count")
    open_count = func.count().filter(is_closed == 0).over().label("open_count")
    posted_at = effective_posted_at()
    posted_day = cast(func.timezone("UTC", posted_at), Date)
    source_rank = _source_rank(sort, posted_at, posted_day)
    selected_columns = [models.Opportunity.id, total_count, open_count]
    if source_rank is not None:
        selected_columns.append(source_rank)
    # The landing-page preference applies to the unfiltered first student page.
    landing = prefer_logos and page == 1 and sort == "student" and not _has_filters(**filters)
    ordering = _feed_ordering(
        sort=sort,
        kind=kind,
        prefer_country=prefer_country,
        student_first=student_first,
        is_closed=is_closed,
        posted_at=posted_at,
        posted_day=posted_day,
        source_rank=source_rank,
    )
    if landing:
        rows = landing_feed_rows(db, base_filters, ordering, limit)
        opportunities = [row.Opportunity for row in rows]
    else:
        query = select(*selected_columns).where(*base_filters).order_by(*ordering)
        rows = db.execute(query.offset((page - 1) * limit).limit(limit)).all()
        opportunities = load_opportunity_page(db, [row.id for row in rows])

    items = [OpportunityListItem.from_model(opportunity) for opportunity in opportunities]
    total = rows[0].total_count if rows else 0
    open_total = rows[0].open_count if rows else 0

    return FeedResponse(items=items, total=total, open_total=open_total, page=page, limit=limit)
