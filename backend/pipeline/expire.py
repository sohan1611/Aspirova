"""Mark opportunities closed when a deadline passed or a crawl proves absence.

Absence closes a listing only when the crawl that missed it could have seen it:
ATS board crawls enumerate one company's board, while only explicitly
allowlisted aggregator crawls enumerate a complete source-wide open inventory.
The row stays status='active' during the 14-day grace window so it remains
visible as closed. Freshness and coverage guards make broken, stale, or
truncated crawls fail safe: weak source evidence closes nothing rather than
mass-retiring the catalogue.
"""

from sqlalchemy import func, or_, select, text, tuple_, update
from sqlalchemy.orm import Session

from core import models
from pipeline.retirement import aggregator_primary_provenance, names_another_board
from pipeline.crawl_safety import blocked_absence_scopes
from core.listing_safety import without_manual_override, without_safety_flag
from core.freshness import verified_expression


def _reason(reason: str):
    return func.coalesce(
        func.nullif(models.Opportunity.meta, text("'null'::jsonb")), text("'{}'::jsonb")
    ).op("||")(func.jsonb_build_object("closed_reason", reason))


# A source belongs here ONLY if one crawl enumerates its complete open inventory,
# so a listing's absence is evidence it is gone. Production on 2026-09-04 proved
# remoteok/himalayas/arbeitnow/jobicy are rolling windows: found/still-open/closed
# was 100/100/1001, 73/56/772, 54/52/165, and 3/2/43. Adding a source here
# without verifying full enumeration will silently close live listings.
# github_lists files enumerate every listing, flipping closed ones to active:false.
# Ingestion has no age filter. Only active/visible, ATS-hosted and wrapped-link
# exclusions apply (plus dedup). Excluded records are never ingested, so they
# cannot be currently open here. Complete coverage requires every configured
# file to parse with >1000 records, before the retirement guards below apply.
FULL_INVENTORY_SOURCES = frozenset({"unstop", "devpost", "devfolio", "github_lists"})

# Fail-safe, not a tuning knob: a crawl that saw less than half of what is
# currently open is not evidence of mass closure.
RETIRE_MIN_COVERAGE = 0.5


CLOSE_BATCH = 500


def _close_absent(session: Session, conditions: tuple, *slow_conditions) -> list[str]:
    """Close rows in short statements: one large UPDATE can pass the 20 s limit.

    Each batch applies every condition, so a listing confirmed since the first
    read stays open. Slow conditions run only there, on the few absent rows.
    """
    ids = sorted(set(session.scalars(select(models.Opportunity.id).where(*conditions))))
    slugs: list[str] = []
    for start in range(0, len(ids), CLOSE_BATCH):
        slugs += session.scalars(
            update(models.Opportunity)
            .where(
                models.Opportunity.id.in_(ids[start : start + CLOSE_BATCH]),
                *conditions,
                *slow_conditions,
            )
            .values(closed_at=func.now(), meta=_reason("absence"))
            .returning(models.Opportunity.slug)
            .execution_options(synchronize_session=False)
        )
    return slugs


def expire_missing_opportunities(session: Session, *, changed_slugs: set[str] | None = None) -> int:
    """Mark active opportunities closed when explicitly expired or absent."""
    blocked_sources, blocked_boards = blocked_absence_scopes(
        session, inventory_sources=FULL_INVENTORY_SOURCES
    )
    deadline_result = session.execute(
        update(models.Opportunity)
        .where(
            models.Opportunity.status == "active",
            models.Opportunity.closed_at.is_(None),
            models.Opportunity.deadline.is_not(None),
            models.Opportunity.deadline < func.now(),
        )
        .values(closed_at=func.now())
        .returning(models.Opportunity.slug)
        .execution_options(synchronize_session=False)
    )
    # Start from the boards. Joined in one step, the planner compared every open
    # listing with every board (8 s for 55,000 listings, against a 20 s limit).
    boards = (
        select(
            models.Company.id.label("company_id"),
            models.SourceState.last_crawled_at.label("last_crawled_at"),
        )
        .where(
            # Workday searches are bounded, even when every requested term finishes.
            # Missing search results are checked through the CXS liveness endpoint.
            models.Source.adapter_key.not_in(("workday", "amazon")),
            models.Source.id.not_in(blocked_sources),
            ~tuple_(models.Source.id, models.SourceState.page_key).in_(blocked_boards),
            models.Source.adapter_key == models.Company.ats_type,
            models.SourceState.source_id == models.Source.id,
            models.SourceState.page_key == models.Company.ats_board_id,
            models.SourceState.last_crawled_at.is_not(None),
            models.SourceState.last_crawled_at > func.now() - text("interval '2 days'"),
        )
        .cte("crawled_boards")
        .prefix_with("MATERIALIZED")
    )
    missing_slugs = _close_absent(
        session,
        (
            models.Opportunity.status == "active",
            models.Opportunity.closed_at.is_(None),
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.company_id == models.Company.id,
            models.Opportunity.company_id == boards.c.company_id,
            ~aggregator_primary_provenance(),
            verified_expression() < boards.c.last_crawled_at - text("interval '6 hours'"),
        ),
        ~names_another_board(),
    )
    # Aggregator opportunities are source-wide, not company-board scoped: measured
    # 858 of 864 active competitions/hackathons had company.ats_type NULL, so the
    # ATS join above could never see them. Only full-inventory adapters can use
    # absence as evidence; rolling-window feeds would collapse their catalogue to
    # one crawl's worth. Some aggregator SourceState rows are keyed per page_key,
    # so absence is compared to the latest crawl state for that source while
    # keeping the same 2-day/6-hour fail-safe guards.
    latest_source_crawl = (
        select(
            models.SourceState.source_id.label("source_id"),
            func.max(models.SourceState.last_crawled_at).label("last_crawled_at"),
        )
        .where(models.SourceState.last_crawled_at.is_not(None))
        .group_by(models.SourceState.source_id)
        .subquery()
    )
    latest_crawl_run = (
        select(
            models.CrawlRun.source_id.label("source_id"),
            models.CrawlRun.started_at.label("started_at"),
            models.CrawlRun.listings_found.label("listings_found"),
            models.CrawlRun.status.label("status"),
            models.CrawlRun.finished_at.label("finished_at"),
            models.CrawlRun.log["coverage"]["status"].astext.label("coverage_status"),
            models.CrawlRun.log["coverage"].astext.label("coverage"),
            func.row_number()
            .over(
                partition_by=models.CrawlRun.source_id,
                order_by=(
                    models.CrawlRun.started_at.desc(),
                    models.CrawlRun.id.desc(),
                ),
            )
            .label("run_rank"),
        )
        .where(
            models.CrawlRun.source_id.is_not(None),
            models.CrawlRun.started_at.is_not(None),
        )
        .subquery()
    )
    currently_open_by_source = (
        select(
            models.Opportunity.primary_source.label("primary_source"),
            func.count(models.Opportunity.id).label("currently_open"),
        )
        .where(
            models.Opportunity.status == "active",
            models.Opportunity.closed_at.is_(None),
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.primary_source.in_(FULL_INVENTORY_SOURCES),
        )
        .group_by(models.Opportunity.primary_source)
        .subquery()
    )
    aggregator_missing_slugs = _close_absent(
        session,
        (
            models.Opportunity.status == "active",
            models.Opportunity.closed_at.is_(None),
            models.Opportunity.company_id == models.Company.id,
            # Full-list provenance remains authoritative after discovery attaches
            # an ATS board to this company. The ATS branch protects aggregator rows.
            models.Opportunity.primary_source.is_not(None),
            models.Opportunity.primary_source.in_(FULL_INVENTORY_SOURCES),
            models.Opportunity.primary_source == models.Source.adapter_key,
            models.Source.id.not_in(blocked_sources),
            latest_source_crawl.c.source_id == models.Source.id,
            latest_source_crawl.c.last_crawled_at.is_not(None),
            latest_source_crawl.c.last_crawled_at > func.now() - text("interval '2 days'"),
            latest_crawl_run.c.source_id == models.Source.id,
            latest_crawl_run.c.run_rank == 1,
            latest_crawl_run.c.status == "success",
            latest_crawl_run.c.finished_at.is_not(None),
            latest_crawl_run.c.started_at > func.now() - text("interval '2 days'"),
            latest_crawl_run.c.listings_found.is_not(None),
            # Recorded incomplete coverage cannot prove source-wide absence.
            or_(
                latest_crawl_run.c.coverage.is_(None),
                latest_crawl_run.c.coverage_status == "complete",
            ),
            currently_open_by_source.c.primary_source == models.Opportunity.primary_source,
            latest_crawl_run.c.listings_found
            >= currently_open_by_source.c.currently_open * RETIRE_MIN_COVERAGE,
            verified_expression()
            < latest_source_crawl.c.last_crawled_at - text("interval '6 hours'"),
        ),
    )
    slugs = {*deadline_result.scalars(), *missing_slugs, *aggregator_missing_slugs}
    if changed_slugs is not None:
        changed_slugs.update(slugs)
    return len(slugs)
