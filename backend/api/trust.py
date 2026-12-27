"""Public crawl and freshness aggregates, with an explicit response allowlist."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api.deps import get_db
from core import models
from core.freshness import (
    SLO_EXCLUSIONS,
    cadence,
    verification_age_hours,
    within_verification_target,
)
from core.opportunity_filters import exclude_stale_opportunities, open_opportunity_filters
from core.timeutil import as_utc
from core.trust import EMPLOYER, SOURCES
from pipeline.crawl_safety import MIN_COMPLETE_BOARDS

router = APIRouter()
logger = logging.getLogger(__name__)
MIN_WORKING_BOARDS = 0.95
CRAWL_LOOKBACK = timedelta(days=30)
REFUSAL_CODES = ("401", "403", "429")


class TrustSource(BaseModel):
    name: str
    type: str
    covers: str
    open_listings: int | None
    last_completed_at: datetime | None
    boards_checked: int | None
    boards_total: int | None
    state: Literal["working", "partial", "disrupted", "unknown"]
    limitation: str


class TrustSummary(BaseModel):
    open_listings: int | None = None
    freshness_population: int | None = None
    within_target: int | None = None
    unconfirmed: int | None = None
    target_population: int | None = None
    target_within: int | None = None
    sources: list[TrustSource]


def _listing_counts(db: Session) -> dict:
    opportunity = models.Opportunity
    rows = db.execute(
        select(
            opportunity.primary_source,
            func.count().label("population"),
            func.count()
            .filter(within_verification_target(verification_age_hours()))
            .label("within"),
            # The WHERE clause already applies the other open-listing rules. Repeating
            # them here unpacked every row's metadata and took 8 s on one CPU.
            func.count().filter(exclude_stale_opportunities()).label("open_listings"),
        )
        .where(*open_opportunity_filters(require_recent_verification=False))
        .group_by(opportunity.primary_source)
    ).mappings()
    return {row["primary_source"]: row for row in rows}


def _crawl_evidence(db: Session, now: datetime) -> dict:
    source, run = models.Source, models.CrawlRun
    key = func.coalesce(source.adapter_key, source.slug)
    log = run.log
    batch = log["freshness_batch"].as_boolean().is_(True)
    board = log["board_token"].as_string()
    refused = log["http_status"].as_string().in_(REFUSAL_CODES)
    cutoff = now - CRAWL_LOOKBACK
    employer_keys = [key for key, value in SOURCES.items() if value[1] == EMPLOYER]
    # ATS board outcomes are not source runs. The source marker summarizes a
    # batch. Aggregators record one source run, without a board token.
    summary = or_(batch, (~key.in_(employer_keys) & board.is_(None)))
    latest = (
        select(
            key.label("key"),
            run.status,
            run.started_at,
            run.finished_at,
            log["coverage"]["status"].as_string().label("coverage"),
            batch.label("batch"),
            log["boards"].label("boards"),
            log["boards_complete"].label("boards_complete"),
            refused.label("refused"),
            func.max(run.finished_at).over(partition_by=key).label("last_completed_at"),
        )
        .join(source, source.id == run.source_id)
        .where(key.in_(tuple(SOURCES)), summary, run.started_at >= cutoff)
        .distinct(key)
        .order_by(key, run.started_at.desc().nulls_last(), run.id.desc())
        .subquery()
    )
    # Refusals explain the latest batch but do not determine its state.
    board_refused = (
        select(1)
        .select_from(run)
        .join(source, source.id == run.source_id)
        .where(
            latest.c.batch,
            key == latest.c.key,
            board.is_not(None),
            run.started_at >= cutoff,
            run.started_at.between(latest.c.started_at, func.coalesce(latest.c.finished_at, now)),
            refused,
        )
        .exists()
    )
    result = db.execute(select(latest, board_refused.label("board_refused"))).mappings()
    return {row["key"]: row for row in result}


def board_counts(run):
    if not run or not run["batch"]:
        return None, None
    checked, total = run.get("boards_complete"), run.get("boards")
    if type(checked) is int and type(total) is int and 0 <= checked <= total:
        return checked, total
    return None, None


def crawl_state(source, run, now):
    if run is None:
        return "unknown"
    status = run["status"]
    timestamp = run["finished_at"] or run["started_at"]
    overdue = timestamp is not None and as_utc(timestamp) < now - timedelta(
        hours=2 * cadence(source).crawl_hours
    )
    if overdue or (not run["batch"] and run["refused"]):
        return "disrupted"
    if run["batch"] and run["finished_at"] is not None:
        checked, total = board_counts(run)
        if checked is not None and total:
            share = checked / total
            if share >= MIN_WORKING_BOARDS:
                return "working"
            return "partial" if share >= MIN_COMPLETE_BOARDS else "disrupted"
    if status in {"failed", "error"}:
        return "disrupted"
    if status == "running" or run["finished_at"] is None:
        return "unknown"
    if status == "partial" or run["coverage"] == "partial":
        return "partial"
    # Some feeds never say how many listings they hold, so their coverage stays
    # unknown. A run that finished without errors is still recent evidence.
    return "working" if status == "success" else "unknown"


def build_summary(counts, evidence, now) -> TrustSummary:
    totals = {}
    if counts is not None:
        rows = list(counts.values())
        totals = {
            "open_listings": sum(row["open_listings"] for row in rows),
            "freshness_population": sum(row["population"] for row in rows),
            "within_target": sum(row["within"] for row in rows),
            "unconfirmed": sum(row["population"] - row["within"] for row in rows),
            "target_population": sum(
                row["population"] for key, row in counts.items() if key not in SLO_EXCLUSIONS
            ),
            "target_within": sum(
                row["within"] for key, row in counts.items() if key not in SLO_EXCLUSIONS
            ),
        }
    sources = []
    for key, (name, source_type, covers, limitation) in SOURCES.items():
        run = evidence.get(key)
        if run and (run["refused"] or run["board_refused"]):
            limitation = "Some requests from our crawler were refused in the latest crawl."
        checked, total = board_counts(run)
        sources.append(
            TrustSource(
                name=name,
                type=source_type,
                covers=covers,
                limitation=limitation,
                open_listings=(
                    None if counts is None else counts.get(key, {}).get("open_listings", 0)
                ),
                last_completed_at=run["last_completed_at"] if run else None,
                boards_checked=checked,
                boards_total=total,
                state=crawl_state(key, run, now),
            )
        )
    return TrustSummary(sources=sources, **totals)


@router.get("/trust", response_model=TrustSummary)
def get_trust(response: Response, db: Session = Depends(get_db)) -> TrustSummary:
    now = datetime.now(UTC)
    failed = False
    try:
        counts = _listing_counts(db)
    except SQLAlchemyError:
        db.rollback()
        logger.warning("Trust listing counts unavailable")
        counts = None
        failed = True
    try:
        evidence = _crawl_evidence(db, now)
    except SQLAlchemyError:
        db.rollback()
        logger.warning("Trust crawl evidence unavailable")
        evidence = {}
        failed = True
    if failed:
        response.headers["Cache-Control"] = "no-store"
        response.status_code = 503
    return build_summary(counts, evidence, now)
