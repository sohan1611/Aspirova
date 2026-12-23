"""Conservative board retirement and soft aging of rolling feeds."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from core import models
from core.freshness import verified_expression
from core.listing_safety import has_manual_closure, safety_flag

DEAD_BOARD_MIN_RUNS = 3
DEAD_BOARD_MIN_SPAN_HOURS = 48
ABSENCE_REOPEN_WINDOW = timedelta(days=14)
GOVERNMENT_NOTICE_SOURCES = frozenset(
    {"meity_careers", "nic_dii", "drdo", "nec_internships", "isro"}
)
ROLLING_WINDOW_TTL_DAYS = {
    "remoteok": 30,
    "arbeitnow": 30,
    "jobicy": 30,
    "himalayas": 60,
    **{source: 45 for source in GOVERNMENT_NOTICE_SOURCES},
}
# Historical TTL values remain for repair scripts and the #162/#163 reopen
# contract. TRUST-02 uses core.freshness for soft aging; none of these TTLs may
# write closed_at. Every confirmation, including unchanged crawls, refreshes
# last_seen_at. Dated notices still have independent deadline closure.
ROLLING_WINDOW_SOURCES = frozenset(ROLLING_WINDOW_TTL_DAYS)
# Himalayas keeps its longer 60-day soft threshold; a 30-day presumption once
# closed 1,679 still-live rows. Positive evidence, not age, now proves closure.


@dataclass(frozen=True)
class DeadBoard:
    source_id: int
    ats: str
    token: str
    state: str
    since: datetime


def meta_without_closed_reason() -> ColumnElement[Any]:
    """Retain a reopen's alert version before discarding closure provenance.

    A crawl refresh is not a new version. Only callers actually clearing a
    closure capture its boundary and confirmation time. Quickly correcting an
    absence closure preserves the existing version of the same posting.
    """
    cleaned = case(
        (
            func.jsonb_typeof(models.Opportunity.meta) == "object",
            models.Opportunity.meta.op("-")(text("'closed_reason'")),
        ),
        else_=models.Opportunity.meta,
    )
    return case(
        (
            and_(
                models.Opportunity.closed_at.is_not(None),
                ~func.coalesce(
                    (models.Opportunity.meta["closed_reason"].astext == "absence")
                    & (models.Opportunity.closed_at >= func.now() - ABSENCE_REOPEN_WINDOW)
                    & (models.Opportunity.closed_at <= func.now()),
                    False,
                ),
            ),
            case(
                (func.jsonb_typeof(cleaned) == "object", cleaned),
                else_=text("'{}'::jsonb"),
            ).op("||")(
                func.jsonb_build_object(
                    "alert_reopened_after",
                    models.Opportunity.closed_at,
                    "alert_reopened_at",
                    func.now(),
                )
            ),
        ),
        else_=cleaned,
    )


def reopen_government_extension(
    opportunity: models.Opportunity,
    source: str,
    deadline: datetime | None,
    *,
    now: datetime | None = None,
) -> bool:
    """A same-ID extension can reverse deadline closure, never a cancellation.

    Called before ingest overwrites the previous cutoff. Require a genuinely
    expired old deadline and closure after it; presence alone is insufficient.
    The existing deadline sweep leaves closed_reason unset.
    """
    checked_at = now or datetime.now(timezone.utc)
    reason = (opportunity.meta or {}).get("closed_reason")
    if (
        safety_flag(opportunity) is None
        and not has_manual_closure(opportunity)
        and "deadline_override" not in (opportunity.meta or {})
        and source in GOVERNMENT_NOTICE_SOURCES
        and opportunity.primary_source == source
        and opportunity.status == "active"
        and opportunity.closed_at is not None
        and opportunity.deadline is not None
        and deadline is not None
        and deadline > checked_at >= opportunity.deadline
        and opportunity.closed_at >= opportunity.deadline
        and reason is None
    ):
        opportunity.meta = {
            **(opportunity.meta or {}),
            "alert_reopened_after": opportunity.closed_at.isoformat(),
            "alert_reopened_at": checked_at.isoformat(),
        }
        opportunity.closed_at = None
        return True
    return False


def aggregator_primary_provenance() -> ColumnElement[bool]:
    """An ATS crawl cannot prove absence from a company's aggregator listings."""
    aggregator = (
        select(models.Source.id)
        .where(
            models.Source.adapter_key == models.Opportunity.primary_source,
            models.Source.type == "aggregator",
        )
        .correlate(models.Opportunity)
        .exists()
    )
    return or_(
        func.coalesce(models.Opportunity.primary_source.in_(ROLLING_WINDOW_SOURCES), False),
        aggregator,
    )


# Boards named in a listing's own link. Links on an employer's own domain and
# short Workable links name no board.
ATS_BOARD_URL_PATTERNS = {
    "greenhouse": (
        r"^https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed(?:[/?#]|$))"
        r"([^/?#]+)(?:[/?#]|$)"
    ),
    "lever": r"^https?://jobs(?:\.eu)?\.lever\.co/([^/?#]+)(?:[/?#]|$)",
    "ashby": r"^https?://jobs\.ashbyhq\.com/([^/?#]+)(?:[/?#]|$)",
    "smartrecruiters": r"^https?://jobs\.smartrecruiters\.com/([^/?#]+)(?:[/?#]|$)",
    "workable": r"^https?://apply\.workable\.com/([^/?#]+)/j/",
    "recruitee": r"^https?://([a-z0-9-]+)\.recruitee\.com/",
    "keka": r"^https?://([a-z0-9-]+)\.keka\.com/careers/",
    "bamboohr": r"^https?://([a-z0-9-]+)\.bamboohr\.com/",
    "personio": r"^https?://([a-z0-9-]+)\.jobs\.personio\.(?:de|com)/",
    "icims": r"^https?://((?:jobs|careers)-[a-z0-9-]+)\.icims\.com/jobs(?:[/?#]|$)",
    "taleo": r"^https?://([a-z0-9-]+)\.taleo\.net/careersection/",
    "oraclecloud": (
        r"^https?://([a-z0-9-]+)\.(?:[a-z0-9-]+\.)+oraclecloud\.com/hcmui/candidateexperience/"
    ),
    "successfactors": r"^https?://[a-z0-9-]+\.successfactors\.(?:com|eu)/[^#]*[?&]company=([^&#]+)",
}
GREENHOUSE_EMBED_BOARD = (
    r"^https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/embed/job_app\?(?:[^#]*&)?for=([^&#]+)"
)
WORKDAY_BOARD_URLS = (
    (
        r"^https?://([a-z0-9-]+)\.(wd[0-9]+)\.myworkdayjobs\.com/"
        r"(?:[a-z]{2}[-_][a-z]{2}/)?(?!wday/|job/)([a-z0-9_-]+)(?:[/?#].*|$)",
        r"\1|\2|\3",
    ),
    (
        r"^https?://(wd[0-9]+)\.myworkdaysite\.com/"
        r"(?:[a-z]{2}[-_][a-z]{2}/)?recruiting/([a-z0-9_-]+)/"
        r"([a-z0-9_-]+)(?:[/?#].*|$)",
        r"\2|\1|\3",
    ),
)


def _board_url_tokens(url: Any) -> dict[str, ColumnElement]:
    url = func.lower(func.btrim(url))
    tokens = {key: func.substring(url, pattern) for key, pattern in ATS_BOARD_URL_PATTERNS.items()}
    tokens["greenhouse"] = func.coalesce(
        tokens["greenhouse"], func.substring(url, GREENHOUSE_EMBED_BOARD)
    )
    tokens["workday"] = case(
        *(
            (url.op("~")(pattern), func.regexp_replace(url, pattern, token))
            for pattern, token in WORKDAY_BOARD_URLS
        ),
        else_=None,
    )
    return tokens


def ats_board_token(url: Any, source: Any) -> ColumnElement[str | None]:
    """The board a link names on one ATS, lower case, for batch SQL only."""
    return func.lower(
        func.replace(
            case(
                _board_url_tokens(url),
                value=source,
                else_=None,
            ),
            "%20",
            " ",
        )
    )


def names_another_board() -> ColumnElement[bool]:
    """The listing's link names a board other than its company's current one.

    A crawl of the current board could not have seen that listing, so its
    absence proves nothing (decision log, 2026-09-04). Links that name no board
    keep the existing rule: the company's current board speaks for them.
    """
    return or_(
        *(
            and_(
                token.is_not(None),
                or_(
                    models.Company.ats_type.is_distinct_from(ats),
                    func.replace(token, "%20", " ").is_distinct_from(
                        func.lower(models.Company.ats_board_id)
                    ),
                ),
            )
            for ats, token in _board_url_tokens(models.Opportunity.apply_url).items()
        )
    )


def find_dead_boards(
    session: Session | Connection, *, now: datetime | None = None
) -> list[DeadBoard]:
    """Rank ALL board runs, including errors and legacy unclassified runs."""
    checked_at = now or datetime.now(timezone.utc)
    token = models.CrawlRun.log["board_token"].astext
    ranked = (
        select(
            models.CrawlRun.source_id.label("source_id"),
            models.Source.adapter_key.label("ats"),
            token.label("token"),
            models.CrawlRun.log["board_state"].astext.label("state"),
            models.CrawlRun.status.label("status"),
            models.CrawlRun.started_at.label("started_at"),
            func.row_number()
            .over(
                partition_by=(models.CrawlRun.source_id, token),
                order_by=(models.CrawlRun.started_at.desc(), models.CrawlRun.id.desc()),
            )
            .label("rank"),
        )
        .join(models.Source, models.Source.id == models.CrawlRun.source_id)
        .where(token.is_not(None))
        .subquery()
    )
    rows = session.execute(select(ranked).where(ranked.c.rank <= DEAD_BOARD_MIN_RUNS)).mappings()
    by_board = defaultdict(list)
    for row in rows:
        by_board[(row["source_id"], row["ats"], row["token"])].append(row)
    dead = []
    for (source_id, ats, board_token), runs in sorted(by_board.items()):
        if len(runs) != DEAD_BOARD_MIN_RUNS:
            continue
        if any(
            run["state"] not in {"not_found", "empty"} or run["status"] in {"failed", "error"}
            for run in runs
        ):
            continue
        times = [run["started_at"] for run in runs]
        if any(value is None for value in times):
            continue
        oldest, newest = min(times), max(times)
        if not checked_at - timedelta(days=2) <= newest <= checked_at:
            continue
        if newest - oldest < timedelta(hours=DEAD_BOARD_MIN_SPAN_HOURS):
            continue
        latest = min(runs, key=lambda run: run["rank"])
        dead.append(DeadBoard(source_id, ats, board_token, latest["state"], oldest))
    return dead


def _board_url_matches(column: Any, ats: str, token: str) -> ColumnElement[bool]:
    """Require a board-qualified URL; external job IDs alone are not board IDs."""
    prefixes = {
        "greenhouse": (
            f"https://boards.greenhouse.io/{token}/",
            f"https://job-boards.greenhouse.io/{token}/",
        ),
        "lever": (f"https://jobs.lever.co/{token}/", f"https://jobs.eu.lever.co/{token}/"),
        "ashby": (f"https://jobs.ashbyhq.com/{token}/",),
        "smartrecruiters": (f"https://jobs.smartrecruiters.com/{token}/",),
        "workable": (f"https://apply.workable.com/{token}/",),
        "recruitee": (f"https://{token}.recruitee.com/",),
        "keka": (f"https://{token}.keka.com/careers/",),
    }.get(ats, ())
    return or_(False, *(column.istartswith(prefix, autoescape=True) for prefix in prefixes))


def retire_dead_board_listings(
    session: Session, *, now: datetime | None = None, changed_slugs: set[str] | None = None
) -> dict[str, int]:
    """Close only rows attributable to the dead board, never other provenance."""
    counts = {}
    for board in find_dead_boards(session, now=now):
        board_link = (
            select(models.OpportunitySource.id)
            .where(
                models.OpportunitySource.opportunity_id == models.Opportunity.id,
                models.OpportunitySource.source_id == board.source_id,
                _board_url_matches(models.OpportunitySource.source_url, board.ats, board.token),
            )
            .exists()
        )
        other_link = (
            select(models.OpportunitySource.id)
            .where(
                models.OpportunitySource.opportunity_id == models.Opportunity.id,
                or_(
                    models.OpportunitySource.source_id != board.source_id,
                    # Unknown/missing URLs also fail safe.
                    ~func.coalesce(
                        _board_url_matches(
                            models.OpportunitySource.source_url, board.ats, board.token
                        ),
                        False,
                    ),
                ),
            )
            .exists()
        )
        result = session.execute(
            update(models.Opportunity)
            .where(
                models.Opportunity.status == "active",
                models.Opportunity.closed_at.is_(None),
                models.Opportunity.company_id == models.Company.id,
                models.Company.ats_type == board.ats,
                models.Company.ats_board_id == board.token,
                ~names_another_board(),
                ~func.coalesce(verified_expression() > board.since, False),
                or_(
                    models.Opportunity.primary_source == board.ats,
                    and_(models.Opportunity.primary_source.is_(None), board_link),
                ),
                or_(
                    _board_url_matches(models.Opportunity.apply_url, board.ats, board.token),
                    board_link,
                ),
                ~other_link,
            )
            .values(
                closed_at=func.now(),
                meta=func.coalesce(
                    func.nullif(models.Opportunity.meta, text("'null'::jsonb")),
                    text("'{}'::jsonb"),
                ).op("||")(func.jsonb_build_object("closed_reason", "dead_board")),
            )
            .returning(models.Opportunity.slug)
            .execution_options(synchronize_session=False)
        )
        slugs = result.scalars().all()
        if changed_slugs is not None:
            changed_slugs.update(slugs)
        counts[f"{board.ats}/{board.token}"] = len(slugs)
    return counts


def retire_rolling_window_listings(session: Session) -> dict[str, int]:
    """Report soft-aged rows; TTL alone no longer writes closed_at (TRUST-02).

    Keep the callable and historical TTL constants for maintenance compatibility
    and re-seen rescue of closures written before TRUST-02.
    """
    from core.freshness import stale_expression

    rows = session.execute(
        select(models.Opportunity.primary_source, func.count())
        .where(
            models.Opportunity.primary_source.in_(ROLLING_WINDOW_SOURCES),
            models.Opportunity.status == "active",
            models.Opportunity.closed_at.is_(None),
            stale_expression(),
        )
        .group_by(models.Opportunity.primary_source)
    ).all()
    counts = dict(rows)
    return {source: counts.get(source, 0) for source in sorted(ROLLING_WINDOW_SOURCES)}
