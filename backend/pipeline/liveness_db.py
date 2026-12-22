"""The database side of a liveness run: which listings to check, and how each
result is written back.

``pipeline.liveness`` does the HTTP checks and runs the loop; every query it
makes goes through this module. Selection reads source cadence from
``core.freshness``; writes close, re-open or re-verify ``opportunities`` rows
and never touch a row a person has overridden (``without_manual_override``) or
flagged as unsafe (``without_safety_flag``).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import (
    BigInteger,
    DateTime,
    case,
    cast,
    column,
    func,
    or_,
    select,
    text,
    tuple_,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from core import models
from core.destination_facts import (
    classify_destination_facts,
    destination_input_key,
    retain_alive_verification,
)
from core.freshness import (
    RESCUE_RECHECK_HOURS,
    RESCUE_WINDOW_DAYS,
    age_stale_expression,
    cadence_value,
    verified_expression,
)
from core.listing_safety import without_manual_override, without_safety_flag
from pipeline.retirement import ROLLING_WINDOW_SOURCES, meta_without_closed_reason

RATE_LIMIT_DEFERRED_AT = "liveness_rate_limit_deferred_at"
WORKDAY_BOARD_CONTACTED_AT = "liveness_workday_board_contacted_at"
# The Tier 1 crawl workflow schedules liveness once a day.
FRESHNESS_RUN_INTERVAL = timedelta(days=1)
PARTIAL_SOURCES = ROLLING_WINDOW_SOURCES | {"workday", "amazon", "hackerearth"}

LivenessStatus = Literal["alive", "closed", "inconclusive"]


@dataclass(frozen=True)
class LivenessCandidate:
    id: int
    apply_url: str
    ats_type: str | None = None
    ats_board_id: str | None = None
    title: str | None = None
    source: str | None = None
    due_at: datetime | None = None


def select_candidates(session: Session, *, limit: int) -> list[LivenessCandidate]:
    checked_at = models.Opportunity.meta["liveness_checked_at"].astext
    rows = session.execute(
        select(
            models.Opportunity.id,
            models.Opportunity.apply_url,
            models.Company.ats_type,
            models.Company.ats_board_id,
            models.Opportunity.primary_source,
            func.greatest(
                models.Opportunity.last_seen_at + text("interval '4 days'"),
                cast(checked_at, DateTime(timezone=True)) + text("interval '3 days'"),
            ).label("due_at"),
        )
        .outerjoin(models.Company, models.Opportunity.company_id == models.Company.id)
        .where(
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.deadline.is_(None),
            models.Opportunity.closed_at.is_(None),
            models.Opportunity.last_seen_at < func.now() - text("interval '4 days'"),
            or_(
                models.Opportunity.primary_source.is_(None),
                models.Opportunity.primary_source.not_in(ROLLING_WINDOW_SOURCES),
            ),
            or_(
                checked_at.is_(None),
                cast(checked_at, DateTime(timezone=True)) < func.now() - text("interval '3 days'"),
            ),
        )
        .order_by(
            checked_at.asc().nulls_first(),
            models.Opportunity.last_seen_at.asc(),
            models.Opportunity.id.asc(),
        )
        .limit(limit)
    ).all()
    return [
        LivenessCandidate(
            id=row.id,
            apply_url=row.apply_url,
            ats_type=row.ats_type,
            ats_board_id=row.ats_board_id,
            source=row.primary_source,
            due_at=row.due_at,
        )
        for row in rows
    ]


def select_freshness_candidates(
    session: Session,
    *,
    limit: int,
    rescue: bool = False,
    now: datetime,
    oldest_unselected: dict[str | None, datetime] | None = None,
    unselected_counts: dict[str | None, int] | None = None,
) -> list[LivenessCandidate]:
    """The scheduled service also checks dated listings and partial feeds.

    Legacy callers retain their undated-only queue. The public worker opts in
    to this cadence queue, with bounded recent-closure rescue as a separate run.
    """
    from pipeline.expire import FULL_INVENTORY_SOURCES

    checked = cast(models.Opportunity.meta["liveness_checked_at"].astext, DateTime(timezone=True))
    deferred = cast(models.Opportunity.meta[RATE_LIMIT_DEFERRED_AT].astext, DateTime(timezone=True))
    verified = verified_expression()
    check_interval = func.make_interval(
        0, 0, 0, 0, RESCUE_RECHECK_HOURS if rescue else cadence_value("check_hours")
    )
    retry_due = or_(checked.is_(None), checked <= now - check_interval)
    recorded_deferral = (
        deferred.is_not(None)
        & or_(checked.is_(None), deferred > checked)
        & or_(verified.is_(None), deferred > verified)
    )
    priority = (
        recorded_deferral.desc(),
        cadence_value("priority"),
        checked.asc().nulls_first(),
        verified.asc(),
    )
    if rescue:
        due_at = func.greatest(models.Opportunity.closed_at, checked + check_interval)
        eligible = (
            (models.Opportunity.closed_at >= now - timedelta(days=RESCUE_WINDOW_DAYS))
            & (models.Opportunity.closed_at <= now)
            & or_(
                models.Opportunity.primary_source.in_(PARTIAL_SOURCES),
                models.Opportunity.meta["closed_reason"].astext == "absence",
                # Before TRUST-02, absence closure had no reason. Restrict unknown
                # reasons to sources that actually support inventory retirement.
                models.Opportunity.primary_source.in_(
                    FULL_INVENTORY_SOURCES
                    | {
                        "greenhouse",
                        "lever",
                        "ashby",
                        "smartrecruiters",
                        "workable",
                        "recruitee",
                        "keka",
                    }
                )
                & models.Opportunity.meta["closed_reason"].astext.is_(None),
            )
        )
    else:
        verification_hours = case(
            (models.Opportunity.primary_source == "workday", cadence_value("target_hours")),
            else_=cadence_value("stale_hours"),
        )
        stale_at = verified + func.make_interval(0, 0, 0, 0, verification_hours)
        due_at = func.coalesce(
            func.greatest(
                verified + check_interval,
                stale_at - FRESHNESS_RUN_INTERVAL,
                checked + check_interval,
            ),
            models.Opportunity.first_seen_at,
        )
        eligible = or_(
            models.Opportunity.closed_at.is_(None),
            models.Opportunity.meta["closed_reason"].astext == "rolling_window_ttl",
        ) & or_(
            verified.is_(None),
            (verified <= now - check_interval) & (stale_at <= now + FRESHNESS_RUN_INTERVAL),
        )
        eligible &= models.Opportunity.primary_source.is_distinct_from(
            "workday"
        ) | ~age_stale_expression(now)
        urgent = (
            (models.Opportunity.deadline_confidence == "explicit")
            & (models.Opportunity.deadline > now)
            & (models.Opportunity.deadline <= now + timedelta(days=7))
        )
        priority = (
            urgent.is_(True).desc(),
            # Historical centre-wide skips were never listing requests.
            (recorded_deferral & models.Opportunity.primary_source.is_distinct_from("workday"))
            .is_(True)
            .desc(),
            verified.asc().nulls_first(),
            cadence_value("priority"),
            checked.asc().nulls_first(),
        )
    candidates = (
        select(
            models.Opportunity.id,
            models.Opportunity.apply_url,
            models.Company.ats_type,
            models.Company.ats_board_id,
            models.Opportunity.title,
            models.Opportunity.primary_source.label("source"),
            cast(due_at, DateTime(timezone=True)).label("due_at"),
        )
        .outerjoin(models.Company, models.Company.id == models.Opportunity.company_id)
        .where(
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            or_(models.Opportunity.deadline.is_(None), models.Opportunity.deadline > now),
            eligible,
            retry_due,
        )
    )
    order = (*priority, models.Opportunity.id)
    if oldest_unselected is not None and not rescue and limit > 1:
        # Reserve queue slots too, so a full Workday backlog cannot hide all
        # non-Workday work from the alternating dispatcher.
        is_workday = (models.Opportunity.primary_source == "workday").is_(True)
        # Each Workday host gets its oldest eligible posting in the queue
        # before a large board fills the remainder with follow-up candidates.
        host = func.split_part(models.Opportunity.apply_url, "/", 3)
        tenant_rank = func.row_number().over(
            partition_by=case((is_workday, host), else_=None), order_by=order
        )
        ranked = candidates.add_columns(
            is_workday.label("is_workday"),
            tenant_rank.label("tenant_rank"),
            func.max(
                cast(
                    models.Opportunity.meta[WORKDAY_BOARD_CONTACTED_AT].astext,
                    DateTime(timezone=True),
                )
            )
            .over(partition_by=case((is_workday, host), else_=None))
            .label("host_contacted"),
            func.row_number().over(order_by=order).label("risk_rank"),
            func.row_number().over(partition_by=is_workday, order_by=order).label("source_rank"),
        ).cte("ranked_liveness")
        preferred = ~ranked.c.is_workday & (ranked.c.source_rank <= max(1, limit * 2 // 5))
        first_workday = ranked.c.is_workday & (ranked.c.tenant_rank == 1)
        chosen = (
            select(ranked)
            .order_by(
                preferred.desc(),
                first_workday.desc(),
                ranked.c.host_contacted.asc().nulls_first(),
                ranked.c.risk_rank,
            )
            .limit(limit)
            .subquery()
        )
        selection = select(*(chosen.c[col.key] for col in candidates.selected_columns)).order_by(
            chosen.c.host_contacted.asc().nulls_first(), chosen.c.risk_rank
        )
    else:
        selection = candidates.order_by(*order).limit(limit)
    rows = [LivenessCandidate(*row) for row in session.execute(selection)]
    if oldest_unselected is not None and len(rows) == limit:
        omitted = candidates.where(
            models.Opportunity.id.not_in([row.id for row in rows])
        ).subquery()
        for source, oldest, count in session.execute(
            select(omitted.c.source, func.min(omitted.c.due_at), func.count()).group_by(
                omitted.c.source
            )
        ):
            oldest_unselected[source] = oldest
            if unselected_counts is not None:
                unselected_counts[source] = count
    return rows


def reopen_verified(
    session: Session,
    checks: list[tuple[LivenessCandidate, LivenessStatus]],
    observations: dict[int, dict],
    checked_at: datetime,
    *,
    rescue: bool,
    confirmed_ids: set[int],
) -> int:
    expected = [
        (c.id, c.apply_url)
        for c, status in checks
        if status == "alive" and can_reopen(c, observations.get(c.id, {}))
    ]
    if not expected:
        return 0
    reopened = session.scalars(
        update(models.Opportunity)
        .where(
            tuple_(models.Opportunity.id, models.Opportunity.apply_url).in_(expected),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.closed_at <= checked_at,
            or_(models.Opportunity.deadline.is_(None), models.Opportunity.deadline > func.now()),
            (
                True
                if rescue
                else models.Opportunity.meta["closed_reason"].astext == "rolling_window_ttl"
            ),
        )
        .values(
            closed_at=None,
            meta=meta_without_closed_reason().op("||")(
                func.jsonb_build_object("liveness_reopened_at", func.now())
            ),
        )
        .execution_options(synchronize_session=False)
        .returning(models.Opportunity.id)
    ).all()
    confirmed_ids.update(reopened)
    return len(reopened)


def can_reopen(candidate: LivenessCandidate, observation: dict) -> bool:
    if (
        observation.get("same_posting") is not True
        or observation.get("evidence") == "workday_cxs_list"
    ):
        return False
    if candidate.source not in ROLLING_WINDOW_SOURCES:
        return True
    # A retained board page can repeat the old title at the old path after expiry.
    # Re-seen inventory still reopens TTL rows in the crawler.
    terminal_host = observation.get("terminal_host")
    return all(
        classify_destination_facts(url)["type"] != "aggregator"
        for url in (candidate.apply_url, f"https://{terminal_host}" if terminal_host else None)
    )


def mark_closed(
    session: Session,
    *,
    opportunity_ids: list[int],
    detected_at: datetime,
    expected_urls: dict[int, str] | None = None,
    confirmed_ids: set[int] | None = None,
) -> int:
    if not opportunity_ids:
        return 0
    statement = (
        update(models.Opportunity)
        .where(
            models.Opportunity.id.in_(opportunity_ids),
            (
                tuple_(models.Opportunity.id, models.Opportunity.apply_url).in_(
                    list(expected_urls.items())
                )
                if expected_urls is not None
                else True
            ),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.closed_at.is_(None),
            models.Opportunity.last_seen_at <= detected_at,
        )
        .values(closed_at=detected_at)
        .execution_options(synchronize_session=False)
    )
    if confirmed_ids is not None:
        closed = session.scalars(statement.returning(models.Opportunity.id)).all()
        confirmed_ids.update(closed)
        return len(closed)
    result = session.execute(statement)
    return int(result.rowcount or 0)


def closure_rejection_reasons(
    session: Session, expected_urls: dict[int, str], detected_at: datetime
) -> dict[int, str]:
    if not expected_urls:
        return {}
    opportunity = models.Opportunity
    reason = case(
        (opportunity.status != "active", "inactive"),
        (opportunity.closed_at.is_not(None), "already_closed"),
        (without_safety_flag().is_not(True), "safety_flag"),
        (without_manual_override().is_not(True), "manual_override"),
        (
            tuple_(opportunity.id, opportunity.apply_url).not_in(list(expected_urls.items())),
            "url_changed",
        ),
        (opportunity.last_seen_at > detected_at, "seen_after_scan"),
        else_="guard_no_match",
    )
    reasons = dict(
        session.execute(
            select(opportunity.id, reason).where(opportunity.id.in_(expected_urls))
        ).all()
    )
    return {
        opportunity_id: reasons.get(opportunity_id, "missing") for opportunity_id in expected_urls
    }


def stamp_checked(session: Session, opportunity_ids: list[int], detected_at: datetime) -> None:
    # JSONB merge preserves summary_source and other metadata. Neither meta nor
    # closed_at changes text columns guarded by migration e5a9c2f1b6d3, so the
    # search trigger returns without recomputing search_tsv.
    session.execute(
        update(models.Opportunity)
        .where(
            models.Opportunity.id.in_(opportunity_ids),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
        )
        .values(
            meta=func.coalesce(
                func.nullif(models.Opportunity.meta, text("'null'::jsonb")), text("'{}'::jsonb")
            ).op("||")(
                func.jsonb_build_object(
                    "liveness_checked_at", detected_at.astimezone(timezone.utc).isoformat()
                )
            )
        )
        .execution_options(synchronize_session=False)
    )


def remember_rate_limit(
    session: Session, candidates: list[LivenessCandidate], detected_at: datetime
) -> None:
    opportunity = models.Opportunity
    checked = cast(opportunity.meta["liveness_checked_at"].astext, DateTime(timezone=True))
    previous = cast(opportunity.meta[RATE_LIMIT_DEFERRED_AT].astext, DateTime(timezone=True))
    session.execute(
        update(opportunity)
        .where(
            tuple_(opportunity.id, opportunity.apply_url).in_(
                [(row.id, row.apply_url) for row in candidates]
            ),
            opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            or_(checked.is_(None), checked < detected_at),
            or_(previous.is_(None), previous < detected_at),
        )
        .values(
            meta=func.coalesce(
                func.nullif(opportunity.meta, text("'null'::jsonb")), text("'{}'::jsonb")
            ).op("||")(
                func.jsonb_build_object(
                    RATE_LIMIT_DEFERRED_AT, detected_at.astimezone(timezone.utc).isoformat()
                )
            )
        )
        .execution_options(synchronize_session=False)
    )


def remember_workday_contact(
    session: Session, candidates: list[LivenessCandidate], detected_at: datetime
) -> None:
    """Rotate contacted boards without stamping listing verification or retry time."""
    opportunity = models.Opportunity
    previous = cast(opportunity.meta[WORKDAY_BOARD_CONTACTED_AT].astext, DateTime(timezone=True))
    session.execute(
        update(opportunity)
        .where(
            tuple_(opportunity.id, opportunity.apply_url).in_(
                [(row.id, row.apply_url) for row in candidates]
            ),
            opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            or_(previous.is_(None), previous < detected_at),
        )
        .values(
            meta=func.coalesce(
                func.nullif(opportunity.meta, text("'null'::jsonb")), text("'{}'::jsonb")
            ).op("||")(
                func.jsonb_build_object(
                    WORKDAY_BOARD_CONTACTED_AT, detected_at.astimezone(timezone.utc).isoformat()
                )
            )
        )
        .execution_options(synchronize_session=False)
    )


def store_observations(
    session: Session,
    checks: list[tuple[LivenessCandidate, LivenessStatus]],
    observations: dict[int, dict],
    checked_at: datetime,
) -> None:
    candidates = [
        (candidate.id, candidate.apply_url)
        for candidate, _ in checks
        if candidate.id in observations
    ]
    if not candidates:
        return
    rows = session.execute(
        select(
            models.Opportunity.id,
            models.Opportunity.apply_url,
            models.Opportunity.primary_source,
            models.Opportunity.company_id,
            models.Opportunity.destination_facts,
            models.Company.domain,
            models.Company.ats_type,
            models.Company.ats_board_id,
        )
        .outerjoin(models.Company, models.Opportunity.company_id == models.Company.id)
        .where(
            tuple_(models.Opportunity.id, models.Opportunity.apply_url).in_(candidates),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
        )
        .with_for_update(of=models.Opportunity)
    ).all()
    updates = []
    for row in rows:
        context = dict(
            source=row.primary_source,
            company_id=row.company_id,
            company_domain=row.domain,
            ats_type=row.ats_type,
            ats_board_id=row.ats_board_id,
        )
        previous = row.destination_facts if isinstance(row.destination_facts, dict) else {}
        computed_at = (
            previous.get("computed_at")
            if previous.get("input_key") == destination_input_key(row.apply_url, **context)
            else None
        )
        facts = classify_destination_facts(
            row.apply_url,
            **context,
            computed_at=computed_at or checked_at.isoformat(),
            observation=observations[row.id],
        )
        updates.append((row.id, retain_alive_verification(facts, previous)))
    if updates:
        parsed = values(
            column("id", BigInteger), column("facts", JSONB), name="destination_updates"
        ).data(updates)
        # One locked read and one write per batch, not per listing. Core bypasses
        # ORM hooks; neither statement changes the opportunity's metadata.
        session.execute(
            update(models.Opportunity)
            .where(models.Opportunity.id == parsed.c.id)
            .values(destination_facts=parsed.c.facts)
            .execution_options(synchronize_session=False)
        )
