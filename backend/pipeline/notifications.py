"""Notification workers with deterministic company and domain matching.

Company alerts are grouped once per user per run: paid users receive them
following crawls and on daily runs; free users receive at most one per UTC
day. The daily digest excludes prior company alerts from its per-user
opportunity list and appends shared hackathon picks. Legacy hackathon opt-outs
suppress those picks. Each digest covers listings first seen since the
reader's previous digest, never repeats what their last week of digests
carried, and only carries listings that are still open; preview_daily_digest
renders the same selection without sending or recording it. Saved-listing updates use the closing_soon email preference.
All entitlements use can(), and sent notification rows provide deduplication.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import cached_property
from time import monotonic

from sqlalchemy import case, func, or_, select, union_all
from sqlalchemy.orm import Session, aliased, joinedload, load_only

from core.opportunity_filters import (
    exclude_closed_competitions,
    exclude_experienced_only_opportunities,
    exclude_school_only_opportunities,
    exclude_stale_opportunities,
    followed_company_match,
    preferred_country_rank,
    student_rank_expression,
)
from core import models
from core.alert_identity import (
    NEW_LISTING_EVENTS,
    SentAlertIndex,
    already_notified,
    announcement_meta,
    collapse_duplicates,
    exclude_sent_ids,
    listing_window,
    load_sent_alert_index,
    role_candidate_filter,
    role_key,
)
from core.alert_relevance import (
    chosen_country,
    eligibility_for,
    pick_reason,
    reader_profile_summary,
    reader_skills,
)
from core.interest_ranking import fts_ranking, rank_profile_query
from core.taxonomy import build_feed_terms, interest_terms, selected_interests
from core.config import get_settings
from core import email_outbox
from core.email_budget import EmailBudget, utc_midnight
from core.email_components import (
    MUTED,
    greeting,
    grouped_cards,
    opportunity_card,
    section,
)
from core.email_templates import email_layout, text_footer
from core.gating import can
from core.mail_recipients import lock_recipient, recipient_filters
from core.timeutil import as_utc
from core.unsubscribe import list_unsubscribe_headers, unsubscribe_url
from pipeline.company_alert_email import CompanyAlertGroup, render_company_alert
from pipeline.hackathon_picks import HACKATHON_DIGEST_SIZE, hackathon_digest_opportunities
from pipeline.programme_watch_notifications import (
    ProgrammeWatchUpdate,
    collect_programme_watch_changes,
    programme_watch_updates,
    render_programme_watch_updates,
)
from pipeline.saved_listing_notifications import (
    load_closure_notice_breaker,
    collect_saved_listing_changes,
    render_saved_notices,
)


def wants(user: models.User, key: str) -> bool:
    prefs = user.notification_prefs
    return not isinstance(prefs, dict) or prefs.get(key) is not False


logger = logging.getLogger(__name__)

COMPANY_ALERT_LOOKBACK = timedelta(hours=72)
DIGEST_GENERIC_SAMPLE_SIZE = 5
DIGEST_PROFILE_SHORTLIST_SIZE = 60
DIGEST_GENERIC_COUNTRY = "IN"
DIGEST_RANKED_COMPANY_RESERVE_SIZE = 2
DAILY_DIGEST_SUBJECT = "Your Aspirova daily digest"
HACKATHON_DIGEST_SUBJECT = "Your Daily Dose of Hackathons 🚀"
COMBINED_DIGEST_SUBJECT = "Your Aspirova daily digest + hackathons 🚀"

# Daily digest window and repeat guard (spec N-05).
#
# Each digest covers listings first seen since this reader's previous
# successful digest. A fixed "last 24 hours" window overlapped whenever the
# scheduler ran late one day and early the next (the cron fires anywhere from
# 04:47 to after 15:00 UTC), so the same listings went out twice; and a day the
# scheduler skipped entirely dropped that day's listings for good. The window
# is never longer than DIGEST_WINDOW_MAX, so a returning reader is not sent a
# week of backlog in one email.
DIGEST_WINDOW_DEFAULT = timedelta(hours=24)
DIGEST_WINDOW_MAX = timedelta(hours=72)
# Nothing that appeared in this reader's digest during the last week is sent to
# them again. For the hackathon picks this is the rule that matters: they are
# chosen per day from the same pool, so a strong listing otherwise reappears
# every morning until it closes.
DIGEST_REPEAT_LOOKBACK = timedelta(days=7)
_HACKATHON_CATEGORIES = {"hackathon", "competition"}


def _already_sent_today(session: Session, user_id, notification_type: str, now: datetime) -> bool:
    """Has this user already had this notification on the same UTC calendar day?

    Replaces a rolling frequency window for the daily digests, because a rolling
    window RATCHETS. Measured: a digest sent late at 15:12 UTC pushed a 20h cap
    to 11:12 the next day, so the morning run at 10:17 skipped all 11 users and
    nobody got that day's email at all. Each late send pushes the next one later
    or kills it outright.

    "At most once per calendar day" is what "daily digest" actually means, and it
    cannot ratchet: a late send today never suppresses tomorrow morning. It still
    makes the workflow's four cron entries safe, since a second firing on the
    same day is skipped exactly as before.
    """
    return (
        session.scalar(
            select(models.Notification.id)
            .where(
                models.Notification.user_id == user_id,
                models.Notification.type == notification_type,
                models.Notification.channel == "email",
                models.Notification.status == "sent",
                models.Notification.sent_at >= utc_midnight(now),
                models.Notification.sent_at < utc_midnight(now) + timedelta(days=1),
            )
            .limit(1)
        )
        is not None
    )


def _digest_open_filters(now: datetime) -> list:
    """An email may only carry listings the reader can still act on.

    status == "active" alone is not enough: a listing closed on absence keeps
    status "active" with closed_at set for its 14-day grace (pipeline/expire.py),
    and hidden rows are moderated out of every public surface.
    """
    return [
        models.Opportunity.is_hidden.is_not(True),
        models.Opportunity.closed_at.is_(None),
        or_(models.Opportunity.deadline.is_(None), models.Opportunity.deadline > now),
    ]


@dataclass(frozen=True)
class DigestHistory:
    """This reader's successful digests inside DIGEST_REPEAT_LOOKBACK."""

    last_sent_at: datetime | None
    recent_ids: frozenset[int]


def _digest_history(session: Session, user_id, now: datetime) -> DigestHistory:
    rows = session.execute(
        select(models.Notification.sent_at, models.Notification.meta)
        .where(
            models.Notification.user_id == user_id,
            models.Notification.type == "digest",
            models.Notification.channel == "email",
            models.Notification.status == "sent",
            models.Notification.sent_at >= now - DIGEST_REPEAT_LOOKBACK,
        )
        .order_by(models.Notification.sent_at.desc())
    ).all()
    recent: set[int] = set()
    for row in rows:
        meta = row.meta if isinstance(row.meta, dict) else {}
        for key in ("opportunity_ids", "hackathon_ids"):
            values = meta.get(key)
            if isinstance(values, list):
                recent.update(value for value in values if isinstance(value, int))
    last_sent_at = as_utc(rows[0].sent_at) if rows and rows[0].sent_at else None
    return DigestHistory(last_sent_at=last_sent_at, recent_ids=frozenset(recent))


def _digest_window_start(history: DigestHistory, now: datetime) -> datetime:
    if history.last_sent_at is None:
        return now - DIGEST_WINDOW_DEFAULT
    return max(history.last_sent_at, now - DIGEST_WINDOW_MAX)


def _digest_since_label(history: DigestHistory, since: datetime, now: datetime) -> str:
    """Name the digest window the way _digest_window_start chose it (N-09)."""
    if history.last_sent_at is not None and since == history.last_sent_at:
        sent = history.last_sent_at
        return f"since your last digest on {sent.day} {sent:%b}"
    days = max(1, round((now - since).total_seconds() / 86400))
    return "in the last 24 hours" if days == 1 else f"in the last {days} days"


def _digest_reason(
    *,
    has_jobs: bool,
    has_events: bool,
    jobs_from_followed: bool,
    since_label: str,
    has_watches: bool = False,
    has_profile_matches: bool = False,
) -> str:
    """Why this reader got this digest, stated as the rule that picked it (N-09)."""
    parts = ["You get this because the daily digest is on."]
    if has_jobs:
        if has_profile_matches:
            parts.append(
                f"The roles include matches to your interests or skills, ranked by relevance, found {since_label}. "
                "Followed companies come first; any remaining picks use the student fallback."
            )
        elif jobs_from_followed:
            parts.append(f"The roles are new at companies you follow, found {since_label}.")
        else:
            parts.append(
                "The roles are the newest internships and jobs for students that we found "
                f"{since_label}, spread across companies. Follow companies to get their "
                "roles first."
            )
    if has_events:
        parts.append(
            "The hackathons and competitions are still open for entry, and none repeat "
            "from your digests of the last 7 days."
        )
    if has_watches:
        parts.append(
            "Programme updates are changes to official application windows for programmes you watch."
        )
    parts.append("Change what you get under Manage email preferences.")
    return " ".join(parts)


def _dream_company_opportunities(
    session: Session,
    user_id,
    since: datetime,
    now: datetime,
    exclude_ids: frozenset[int] = frozenset(),
) -> list[models.Opportunity]:
    return list(
        session.scalars(
            select(models.Opportunity)
            .options(joinedload(models.Opportunity.company))
            .join(
                models.DreamCompany,
                models.DreamCompany.company_id == models.Opportunity.company_id,
            )
            .where(
                models.DreamCompany.user_id == user_id,
                followed_company_match(),
                models.Opportunity.status == "active",
                listing_window(since),
                exclude_stale_opportunities(now),
                *_digest_open_filters(now),
                *exclude_sent_ids(exclude_ids),
            )
            .order_by(models.Opportunity.first_seen_at.desc())
        ).all()
    )


def _generic_recent_opportunities(
    session: Session,
    since: datetime,
    limit: int,
    now: datetime,
    exclude_ids: frozenset[int] = frozenset(),
    country: str = DIGEST_GENERIC_COUNTRY,
) -> list[models.Opportunity]:
    if limit <= 0:
        return []

    country_rank = preferred_country_rank(country)
    student_rank = student_rank_expression()
    ranking_order = [
        country_rank.asc(),
        student_rank.asc(),
        models.Company.prestige_rank.asc().nullslast(),
        models.Opportunity.first_seen_at.desc(),
        models.Opportunity.id.desc(),
    ]
    ranked_opportunities = (
        select(
            models.Opportunity,
            country_rank.label("country_rank"),
            student_rank.label("student_rank"),
            models.Company.prestige_rank.label("prestige_rank"),
            func.row_number()
            .over(
                partition_by=models.Opportunity.company_id,
                order_by=ranking_order,
            )
            .label("company_row_number"),
        )
        .outerjoin(models.Company, models.Company.id == models.Opportunity.company_id)
        .where(
            models.Opportunity.status == "active",
            listing_window(since),
            exclude_stale_opportunities(now),
            *_digest_open_filters(now),
            *exclude_sent_ids(exclude_ids),
            models.Opportunity.category.in_(["internship", "job"]),
            student_rank < 2,
        )
        .subquery()
    )
    opportunity = aliased(models.Opportunity, ranked_opportunities)

    # The prestige reserve draws only from roles open to the reader's country
    # (local, or remote with no country) whenever any such role exists, so a
    # famous company's role abroad cannot take a slot ahead of local roles.
    # With no open roles at all, the reserve behaves exactly as before.
    best_country_rank = session.scalar(select(func.min(ranked_opportunities.c.country_rank)))
    reserve_country_rank = 1 if best_country_rank is not None and best_country_rank <= 1 else 2

    ranked_company_opportunities = list(
        session.scalars(
            select(opportunity)
            .where(
                ranked_opportunities.c.company_row_number == 1,
                ranked_opportunities.c.prestige_rank.is_not(None),
                ranked_opportunities.c.country_rank <= reserve_country_rank,
            )
            .order_by(
                ranked_opportunities.c.country_rank.asc(),
                ranked_opportunities.c.prestige_rank.asc(),
                ranked_opportunities.c.student_rank.asc(),
                ranked_opportunities.c.first_seen_at.desc(),
                ranked_opportunities.c.id.desc(),
            )
            .limit(min(DIGEST_RANKED_COMPANY_RESERVE_SIZE, limit))
        ).all()
    )

    reserved_company_ids = [
        opportunity.company_id
        for opportunity in ranked_company_opportunities
        if opportunity.company_id is not None
    ]
    remaining_limit = limit - len(ranked_company_opportunities)
    fill_opportunities: list[models.Opportunity] = []
    if remaining_limit > 0:
        fill_filters = [ranked_opportunities.c.company_row_number == 1]
        if reserved_company_ids:
            fill_filters.append(
                or_(
                    ranked_opportunities.c.company_id.is_(None),
                    ranked_opportunities.c.company_id.not_in(reserved_company_ids),
                )
            )
        fill_opportunities = list(
            session.scalars(
                select(opportunity)
                .where(*fill_filters)
                .order_by(
                    ranked_opportunities.c.country_rank.asc(),
                    ranked_opportunities.c.student_rank.asc(),
                    ranked_opportunities.c.prestige_rank.asc().nullslast(),
                    ranked_opportunities.c.first_seen_at.desc(),
                    ranked_opportunities.c.id.desc(),
                )
                .limit(remaining_limit)
            ).all()
        )

    selected_ids = [
        opportunity.id for opportunity in [*ranked_company_opportunities, *fill_opportunities]
    ]
    if not selected_ids:
        return []

    selected = list(
        session.scalars(
            select(opportunity)
            .options(joinedload(opportunity.company))
            .where(
                ranked_opportunities.c.company_row_number == 1,
                ranked_opportunities.c.id.in_(selected_ids),
            )
            .order_by(
                ranked_opportunities.c.country_rank.asc(),
                ranked_opportunities.c.student_rank.asc(),
                ranked_opportunities.c.prestige_rank.asc().nullslast(),
                ranked_opportunities.c.first_seen_at.desc(),
                ranked_opportunities.c.id.desc(),
            )
            .limit(limit)
        ).all()
    )
    # The per-company ranking chooses roles, not their crawler copy. Revisit
    # only those roles within the same eligible pool before choosing the link.
    copies = session.scalars(
        select(opportunity)
        .options(joinedload(opportunity.company))
        .where(role_candidate_filter(selected, opportunity))
    ).all()
    selected_roles = {role_key(o) for o in selected}
    return collapse_duplicates([*selected, *(o for o in copies if role_key(o) in selected_roles)])


def _profile_recent_opportunities(
    session: Session,
    user: models.User,
    since: datetime,
    now: datetime,
    exclude_ids: frozenset[int],
    country: str,
) -> tuple[list[models.Opportunity], dict[int, dict], set[str]]:
    """Bounded ranking and batched eligibility, with no per-candidate queries.

    Profile selection adds at most THREE queries per reader: (1) 60 lean ranked
    rows, (2) their eligible role copies plus descriptions for this shortlist,
    (3) exact matched-term evidence for only the final profile picks, below.
    Country only breaks equal relevance scores. No refill scans the full window.
    """
    profile = user.field_profile if isinstance(user.field_profile, dict) else {}
    skills = reader_skills(user)
    terms = build_feed_terms(profile, skills)
    if not terms:
        return [], {}, set()
    _, rank = fts_ranking(terms)
    # Leave large text, embedding and search_tsv out of the shortlist transfer.
    # raiseload guards against accidentally fetching deferred fields per row.
    columns = (
        models.Opportunity.id,
        models.Opportunity.slug,
        models.Opportunity.company_id,
        models.Opportunity.title,
        models.Opportunity.title_normalized,
        models.Opportunity.category,
        models.Opportunity.country,
        models.Opportunity.is_remote,
        models.Opportunity.location,
        models.Opportunity.apply_url,
        models.Opportunity.first_seen_at,
        models.Opportunity.last_seen_at,
        models.Opportunity.deadline,
        models.Opportunity.deadline_confidence,
        models.Opportunity.meta,
    )
    base_filters = [
        models.Opportunity.status == "active",
        listing_window(since),
        exclude_stale_opportunities(now),
        *_digest_open_filters(now),
        *exclude_sent_ids(exclude_ids),
        models.Opportunity.category.in_(["internship", "job"]),
        student_rank_expression() < 2,
    ]
    query = (
        select(models.Opportunity, rank.label("profile_rank"))
        .options(joinedload(models.Opportunity.company), load_only(*columns, raiseload=True))
        .where(*base_filters)
    )
    query = rank_profile_query(
        query,
        terms,
        tie_breakers=[
            preferred_country_rank(country).asc(),
            models.Opportunity.last_seen_at.desc(),
            models.Opportunity.id.desc(),
        ],
    )
    rows = session.execute(query.limit(DIGEST_PROFILE_SHORTLIST_SIZE)).unique().all()
    if not rows:
        return [], {}, set()
    matched_roles = collapse_duplicates(row.Opportunity for row in rows)
    copies = session.scalars(
        select(models.Opportunity)
        .options(
            joinedload(models.Opportunity.company),
            load_only(*columns, models.Opportunity.description_raw, raiseload=True),
        )
        .where(
            *base_filters,
            or_(
                models.Opportunity.id.in_([row.Opportunity.id for row in rows]),
                role_candidate_filter(matched_roles),
            ),
        )
    ).all()
    roles = {role_key(o) for o in matched_roles}
    pool = [*(row.Opportunity for row in rows), *(o for o in copies if role_key(o) in roles)]
    # An unknown duplicate must not bypass a restriction stated by another copy.
    blocked_roles = {role_key(o) for o in pool if eligibility_for(o, user).excluded}
    candidates = collapse_duplicates(o for o in pool if role_key(o) not in blocked_roles)
    # A role keeps its best matching source's rank even when its employer copy
    # lacks those terms. Term queries and reason snapshots wait for final picks.
    by_role = {}
    for row in rows:
        by_role.setdefault(role_key(row.Opportunity), row)
    evidence = {
        opportunity.id: {
            "rank": float(by_role[role_key(opportunity)].profile_rank),
            "match_source_id": by_role[role_key(opportunity)].Opportunity.id,
        }
        for opportunity in candidates
    }
    return candidates, evidence, blocked_roles


def _profile_pick_reasons(
    session: Session,
    user: models.User,
    opportunities: list[models.Opportunity],
    evidence: dict[int, dict],
) -> dict[int, dict]:
    """Third and last profile query: exact term evidence for final picks only."""
    if not opportunities:
        return {}
    profile = user.field_profile if isinstance(user.field_profile, dict) else {}
    skills = reader_skills(user)
    terms = build_feed_terms(profile, skills)
    term_index = case(
        *((fts_ranking([term])[0], index) for index, term in enumerate(terms)),
        else_=None,
    ).label("matched_term_index")
    source_ids = {evidence[o.id]["match_source_id"] for o in opportunities}
    matches = {
        row.id: row.matched_term_index
        for row in session.execute(
            select(models.Opportunity.id, term_index).where(models.Opportunity.id.in_(source_ids))
        ).all()
    }
    labels = {
        term: interest["label"]
        for interest in reversed(selected_interests(profile))
        for term in interest_terms(interest)
    }
    reasons = {}
    for opportunity in opportunities:
        source = evidence[opportunity.id]
        index = matches.get(source["match_source_id"])
        if index is None:
            continue
        term = terms[index]
        if term in labels:
            code, text = "profile_interest", f"Matches your interest: {labels[term]}"
        else:
            name = next((skill for skill in skills if skill.strip().lower() == term), term)
            code, text = "skill", f"Uses your skill: {name}"
        reasons[opportunity.id] = {
            **pick_reason(opportunity, user, code, text, matched_term=term, rank=source["rank"]),
            "match_source_id": source["match_source_id"],
        }
    return reasons


def send_email(
    to: str, subject: str, html: str, text: str, headers: dict[str, str] | None = None
) -> bool:
    """Load the transport only on an actual send, keeping offline rendering pure."""
    from core.email_client import send_email as deliver

    return deliver(to, subject, html, text, headers=headers)


def _render_digest(
    opportunities: list[models.Opportunity],
    unsub_url: str | None = None,
    *,
    display_name: str | None = None,
    now: datetime | None = None,
    hackathons: list[models.Opportunity] | None = None,
    jobs_from_followed: bool = False,
    since_label: str = "since your last digest",
    programme_updates: list[ProgrammeWatchUpdate] | None = None,
    reasons: dict[str, dict] | None = None,
) -> tuple[str, str]:
    current = now or datetime.now(timezone.utc)
    jobs = [o for o in opportunities if o.category not in _HACKATHON_CATEGORIES]
    events = [o for o in opportunities if o.category in _HACKATHON_CATEGORIES]
    existing_ids = {o.id for o in opportunities if o.id is not None}
    events.extend(o for o in (hackathons or []) if o.id is None or o.id not in existing_ids)
    job_count, event_count = len(jobs), len(events)
    opportunity_noun = "opportunity" if job_count == 1 else "opportunities"
    hackathon_noun = "hackathon" if event_count == 1 else "hackathons"
    if jobs and events:
        summary = (
            f"{job_count} new {opportunity_noun} and {event_count} {hackathon_noun} "
            "picked for you today"
        )
    elif events:
        event_noun = (
            "hackathon or competition" if event_count == 1 else "hackathons and competitions"
        )
        summary = f"{event_count} {event_noun} you can still enter"
    elif jobs:
        summary = f"{job_count} new {opportunity_noun} picked for you today"
    else:
        count = len(programme_updates or [])
        noun = "programme update" if count == 1 else "programme updates"
        summary = f"{count} {noun} for programmes you watch"
    if programme_updates and (jobs or events):
        count = len(programme_updates)
        noun = "programme update" if count == 1 else "programme updates"
        summary += f", plus {count} {noun}"
    reason_lines = {
        int(identity): reason["text"] + ". " + reason["eligibility"]["text"]
        for identity, reason in (reasons or {}).items()
    }
    body, cards_text, first_card = grouped_cards(jobs, now=current, reasons=reason_lines)
    if events:
        cards = [
            opportunity_card(
                o,
                now=current,
                button_url=o.apply_url,
                button_label="View & Enter",
                deadline_policy="any",
                reason_text=reason_lines.get(o.id),
            )
            for o in events
        ]
        body += section(
            "Hackathons & competitions",
            event_count,
            "".join(h for h, _ in cards),
            see_all_url=f"{get_settings().site_url.rstrip('/')}/competitions",
        )
        event_text = "Hackathons & competitions\n\n" + "\n\n".join(t for _, t in cards)
        cards_text = "\n\n".join(part for part in [cards_text, event_text] if part)
        if not first_card:
            company = events[0].company.name if events[0].company else "Unknown"
            first_card = f"{events[0].title} at {company}"
    watch_html, watch_text = render_programme_watch_updates(programme_updates or [])
    body += watch_html
    cards_text = "\n\n".join(part for part in (cards_text, watch_text) if part)
    reason = _digest_reason(
        has_jobs=bool(jobs),
        has_events=bool(events),
        jobs_from_followed=jobs_from_followed,
        since_label=since_label,
        has_watches=bool(programme_updates),
        has_profile_matches=any(
            r["code"] in {"profile_interest", "skill"} for r in (reasons or {}).values()
        ),
    )
    html = email_layout(
        title="Your daily opportunity digest",
        kind_label="Daily digest",
        greeting=greeting(display_name),
        summary=summary,
        preheader=summary + (f" — {first_card}" if first_card else ""),
        body_html=body,
        unsubscribe_url=unsub_url,
        cta_label="See all on Aspirova",
        cta_url=get_settings().site_url,
        footer_note=reason,
    )
    text = "\n\n".join(
        [greeting(display_name), summary, cards_text, reason, text_footer(unsub_url)]
    )
    return html, text


_CLOSING_SOON_REASON = (
    "You get this because you saved these listings. A deadline shown here, as its source states it, "
    "falls within the next 3 days; early closures and safety warnings are included too. "
    "Turn email off under Manage email preferences. In-app warnings stay on."
)


def _render_closing_soon(
    opportunities: list[models.Opportunity],
    now: datetime,
    unsub_url: str | None = None,
    *,
    display_name: str | None = None,
    safety: list[models.Opportunity] | None = None,
    closed: list[models.Opportunity] | None = None,
) -> tuple[str, str]:
    safety, closed = safety or [], closed or []
    if len(opportunities) == 1:
        opportunity = opportunities[0]
        assert opportunity.deadline is not None
        days_remaining = (opportunity.deadline.date() - now.date()).days
        if days_remaining <= 0:
            timing = "today"
        elif days_remaining == 1:
            timing = "tomorrow"
        else:
            timing = f"in {days_remaining} days"
        subject = f"'{opportunity.title}' closes {timing}"
    else:
        subject = f"{len(opportunities)} opportunities closing soon"

    if safety:
        subject = "Safety warning about a listing you saved"
    elif closed:
        subject = "A listing you saved has closed"

    items = sorted(
        (o for o in opportunities if o.deadline is not None), key=lambda o: as_utc(o.deadline)
    )
    cards = [
        opportunity_card(o, now=now, button_url=o.apply_url, deadline_policy="any")[0]
        for o in items
    ]
    safety_html, _ = render_saved_notices(safety, safety=True, now=now)
    closed_html, _ = render_saved_notices(closed, safety=False, now=now)
    count = len(opportunities)
    summary = (
        f"{count} saved {'opportunity closes' if count == 1 else 'opportunities close'} "
        "in the next 3 days"
    )
    if safety or closed:
        # Name only the sections present, singular when there is one item.
        summary = ", ".join(
            f"{n} {singular if n == 1 else plural}"
            for n, singular, plural in (
                (len(safety), "safety warning", "safety warnings"),
                (len(closed), "early closure", "early closures"),
                (count, "closing soon", "closing soon"),
            )
            if n
        )
    html = email_layout(
        title="Saved listing updates",
        kind_label="Saved listings",
        unsubscribe_url=unsub_url,
        greeting=greeting(display_name),
        summary=summary,
        preheader=summary,
        body_html=safety_html
        + closed_html
        + (section("Closing soon", count, "".join(cards)) if cards else "")
        + (
            f'<p class="em-muted" style="color:{MUTED};font-size:14px;line-height:20px">'
            "Deadlines can change. Please verify them at the linked source.</p>"
            if cards
            else ""
        ),
        cta_label="Review your saved opportunities",
        cta_url=f"{get_settings().site_url.rstrip('/')}/saved",
        footer_note=_CLOSING_SOON_REASON,
    )
    return subject, html


def _render_closing_soon_text(
    opportunities: list[models.Opportunity],
    unsub_url: str | None = None,
    *,
    display_name: str | None = None,
    now: datetime | None = None,
    safety: list[models.Opportunity] | None = None,
    closed: list[models.Opportunity] | None = None,
) -> str:
    current = now or datetime.now(timezone.utc)
    items = sorted(
        (o for o in opportunities if o.deadline is not None), key=lambda o: as_utc(o.deadline)
    )
    cards = [
        opportunity_card(o, now=current, button_url=o.apply_url, deadline_policy="any")[1]
        for o in items
    ]
    _, safety_text = render_saved_notices(safety or [], safety=True, now=current)
    _, closed_text = render_saved_notices(closed or [], safety=False, now=current)
    return "\n\n".join(
        part
        for part in [
            greeting(display_name),
            safety_text,
            closed_text,
            "Closing soon" if cards else "",
            *cards,
            "Deadlines can change. Please verify them at the linked source." if cards else "",
            _CLOSING_SOON_REASON,
            text_footer(unsub_url),
        ]
        if part
    )


class _HackathonPicks:
    """The day's hackathon picks, re-chosen only for a reader who already saw one.

    Every reader shares the default picks, selected once per run as before. A
    reader whose recent digests already carried one of them gets picks chosen
    with everything recently sent to them excluded, cached per exclusion set so
    readers with the same history share one selection.
    """

    def __init__(self, session: Session, now: datetime) -> None:
        self._session = session
        self._now = now
        self._excluding: dict[frozenset[int], list[models.Opportunity]] = {}

    @cached_property
    def default(self) -> list[models.Opportunity]:
        return hackathon_digest_opportunities(self._session, self._now)

    def for_reader(self, recent_ids: frozenset[int]) -> list[models.Opportunity]:
        if not recent_ids.intersection(o.id for o in self.default):
            return self.default
        if recent_ids not in self._excluding:
            # Positional on purpose: tests replace the selector with *args stubs.
            self._excluding[recent_ids] = hackathon_digest_opportunities(
                self._session, self._now, HACKATHON_DIGEST_SIZE, recent_ids
            )
        return self._excluding[recent_ids]


@dataclass
class DigestDraft:
    """One reader's digest as it would go out now. Empty means nothing to send."""

    window_start: datetime
    opportunities: list[models.Opportunity] = field(default_factory=list)
    hackathons: list[models.Opportunity] = field(default_factory=list)
    programme_updates: list[ProgrammeWatchUpdate] = field(default_factory=list)
    subject: str | None = None
    html: str | None = None
    text: str | None = None
    reasons: dict[str, dict] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.opportunities and not self.hackathons and not self.programme_updates


def compose_daily_digest(
    session: Session,
    user: models.User,
    now: datetime,
    picks: _HackathonPicks,
    *,
    include_recommendations: bool = True,
) -> DigestDraft:
    """Select and render one reader's digest. Sends nothing and records nothing."""
    history = _digest_history(session, user.id, now)
    since = _digest_window_start(history, now)
    sent_index: SentAlertIndex | None = None

    # Positional arguments on purpose: tests replace these selectors with
    # (session, user_id, *args) stubs.
    def unannounced(candidates: list[models.Opportunity]) -> list[models.Opportunity]:
        nonlocal sent_index
        if not candidates:
            return []
        # At most two identity queries per reader for the entire composition,
        # shared by followed-company, generic and hackathon candidate checks.
        # The digest window history retains its single separate existing query.
        if sent_index is None:
            sent_index = load_sent_alert_index(
                session,
                user.id,
                events=NEW_LISTING_EVENTS,
                since=now - DIGEST_REPEAT_LOOKBACK,
            )
        notified = sent_index.already_notified(candidates)
        return [o for o in candidates if o.id not in notified]

    # Reopened rows may pass the recent-ID guard; identity versions decide
    # whether this particular reader has already seen the reopening.
    opportunities = unannounced(
        _dream_company_opportunities(session, user.id, since, now, history.recent_ids)
        if include_recommendations
        else []
    )
    jobs_from_followed = bool(opportunities)
    followed_roles = {role_key(o) for o in opportunities}
    profile = user.field_profile if isinstance(user.field_profile, dict) else {}
    country = chosen_country(profile) or DIGEST_GENERIC_COUNTRY
    if include_recommendations and not opportunities:
        # The generic fallback is a separate, unrelated query (all recent active
        # opportunities, not just dream-company ones) - it must ALSO exclude
        # already-alerted ones, or an opportunity excluded above (because a Pro
        # user's dream company already got it as an instant alert) can leak
        # right back in here, since it's still a perfectly real, recent, active
        # opportunity as far as this second query is concerned.
        opportunities = unannounced(
            _generic_recent_opportunities(
                session, since, DIGEST_GENERIC_SAMPLE_SIZE, now, history.recent_ids, country
            )
        )
    job_ids = {o.id for o in opportunities}
    hackathons = (
        unannounced([o for o in picks.for_reader(history.recent_ids) if o.id not in job_ids])
        if include_recommendations and wants(user, "hackathon_digest")
        else []
    )
    # Preserve the old send gate: a profile match cannot create a digest that
    # the followed/generic/hackathon/watch paths would not have sent today.
    programme_updates = programme_watch_updates(session, user, now)
    had_legacy_content = bool(opportunities or hackathons or programme_updates)
    has_profile = bool(profile.get("interests") or profile.get("divisions") or reader_skills(user))
    profile_reasons: dict[int, dict] = {}
    if include_recommendations and has_profile and had_legacy_content:
        # Strict checks also cover legacy fallback slots for these readers, so
        # a rejected profile match cannot re-enter through the generic path.
        opportunities = [o for o in opportunities if not eligibility_for(o, user).excluded]
        hackathons = [o for o in hackathons if not eligibility_for(o, user).excluded]
        followed = [o for o in opportunities if role_key(o) in followed_roles]
        slots = max(0, DIGEST_GENERIC_SAMPLE_SIZE - len(followed))
        if slots:
            matched, profile_evidence, blocked_roles = _profile_recent_opportunities(
                session, user, since, now, history.recent_ids, country
            )
            opportunities = [o for o in opportunities if role_key(o) not in blocked_roles]
            hackathons = [o for o in hackathons if role_key(o) not in blocked_roles]
            followed = [o for o in followed if role_key(o) not in blocked_roles]
            slots = max(0, DIGEST_GENERIC_SAMPLE_SIZE - len(followed))
            followed_keys = {role_key(o) for o in followed}
            matched = unannounced([o for o in matched if role_key(o) not in followed_keys])[:slots]
            profile_reasons = _profile_pick_reasons(session, user, matched, profile_evidence)
            matched = [o for o in matched if o.id in profile_reasons]
            matched_keys = {role_key(o) for o in matched}
            fallback = [o for o in opportunities if role_key(o) not in followed_keys | matched_keys]
            opportunities = [*followed, *matched, *fallback[: slots - len(matched)]]
    path_reasons = {}
    for opportunity in [*opportunities, *hackathons]:
        key = role_key(opportunity)
        if key in followed_roles:
            reason = pick_reason(opportunity, user, "company_follow", "Company you follow")
        elif opportunity.id in profile_reasons:
            reason = profile_reasons[opportunity.id]
        elif opportunity in hackathons:
            reason = pick_reason(
                opportunity, user, "hackathon", "Still-open hackathon or competition"
            )
        else:
            reason = pick_reason(
                opportunity, user, "generic", "Recent student pick, spread across companies"
            )
        path_reasons.setdefault(key, reason)
    # Collapse across sections as well: a followed competition can also be a
    # shared hackathon pick. Preserve the section occupied by its winning row.
    collapsed = collapse_duplicates([*opportunities, *hackathons])
    hackathon_ids = {o.id for o in hackathons}
    opportunities = [o for o in collapsed if o.id not in hackathon_ids]
    hackathons = [o for o in collapsed if o.id in hackathon_ids]
    draft = DigestDraft(
        window_start=since,
        opportunities=opportunities,
        hackathons=hackathons,
        programme_updates=programme_updates,
    )
    if draft.empty:
        return draft
    for position, opportunity in enumerate([*opportunities, *hackathons], start=1):
        reason = path_reasons[role_key(opportunity)]
        # Collapse may have replaced a crawler copy. Snapshot the actual mailed
        # row and its source evidence, while retaining the reason for the role.
        draft.reasons[str(opportunity.id)] = {
            **reason,
            **{
                key: value
                for key, value in pick_reason(
                    opportunity, user, reason["code"], reason["text"]
                ).items()
                if key in {"eligibility", "opportunity"}
            },
            "position": position,
        }

    has_jobs = any(o.category not in _HACKATHON_CATEGORIES for o in opportunities)
    has_hackathons = bool(hackathons) or any(
        o.category in _HACKATHON_CATEGORIES for o in opportunities
    )
    if draft.programme_updates:
        draft.subject = DAILY_DIGEST_SUBJECT
    elif has_jobs and has_hackathons:
        draft.subject = COMBINED_DIGEST_SUBJECT
    elif has_hackathons:
        draft.subject = HACKATHON_DIGEST_SUBJECT
    else:
        draft.subject = DAILY_DIGEST_SUBJECT
    draft.html, draft.text = _render_digest(
        opportunities,
        unsubscribe_url(user.id, "daily_digest"),
        display_name=user.display_name,
        now=now,
        hackathons=hackathons,
        jobs_from_followed=jobs_from_followed,
        since_label=_digest_since_label(history, since, now),
        programme_updates=draft.programme_updates,
        reasons=draft.reasons,
    )
    return draft


def preview_daily_digest(
    session: Session, user: models.User, *, now: datetime | None = None
) -> DigestDraft:
    """What this reader's next digest would contain if it went out now.

    Read-only: nothing is sent or recorded, so a preview never counts toward the
    daily cap or the repeat guard.
    """
    now = as_utc(now or datetime.now(timezone.utc))
    return compose_daily_digest(
        session,
        user,
        now,
        _HackathonPicks(session, now),
        include_recommendations=bool(can(session, user, "daily_digest")),
    )


def _digest_readers(session: Session, now: datetime) -> list[models.User]:
    """Budget fairness, independent of digest selection (one batched query).

    Rank unresolved prior-day budget deferrals first, then most recent explicit
    activity, then total activity count, then oldest successful digest, then id.
    Activity is creation of bookmarks (all statuses), searches, programme
    watches and company follows. View/action counters have no user identity;
    User has no updated_at, and Auth sign-in timestamps miss token refreshes.
    Worker-updated watch/search cursors are deliberately not activity signals.
    """
    activity = union_all(
        *[
            select(model.user_id, model.created_at.label("at"))
            for model in (
                models.Bookmark,
                models.SavedSearch,
                models.ProgrammeWatch,
                models.DreamCompany,
            )
        ]
    ).subquery()
    scores = (
        select(
            activity.c.user_id,
            func.max(activity.c.at).label("recent"),
            func.count().label("count"),
        )
        .group_by(activity.c.user_id)
        .subquery()
    )
    ledger = (
        select(
            models.Notification.user_id,
            func.max(case((models.Notification.status == "sent", models.Notification.id))).label(
                "sent_id"
            ),
            func.max(
                case((models.Notification.status == "sent", models.Notification.sent_at))
            ).label("last_sent"),
            func.max(
                case(
                    (
                        (models.Notification.status == "deferred")
                        & (models.Notification.meta["reason"].astext == "budget")
                        & (
                            models.Notification.meta["deferred_at"].astext
                            < utc_midnight(now).isoformat()
                        ),
                        models.Notification.id,
                    )
                )
            ).label("deferred_id"),
        )
        .where(
            models.Notification.type == "digest",
            models.Notification.channel == "email",
            models.Notification.status.in_(["sent", "deferred"]),
        )
        .group_by(models.Notification.user_id)
        .subquery()
    )
    return list(
        session.scalars(
            select(models.User)
            .outerjoin(scores, scores.c.user_id == models.User.id)
            .outerjoin(ledger, ledger.c.user_id == models.User.id)
            .where(*recipient_filters())
            .order_by(
                func.coalesce(
                    ledger.c.deferred_id > func.coalesce(ledger.c.sent_id, 0), False
                ).desc(),
                scores.c.recent.desc().nullslast(),
                scores.c.count.desc().nullslast(),
                ledger.c.last_sent.asc().nullsfirst(),
                models.User.id.asc(),
            )
        ).all()
    )


def _mark_digest_budget_deferral(session: Session, user_id, now: datetime) -> None:
    # The recipient lock serializes insertions. These rows have no sent_at or
    # outbox_id, so only the digest fairness ledger sees them as delivery data.
    start = utc_midnight(now)
    marker = session.scalar(
        select(models.Notification.id)
        .where(
            models.Notification.user_id == user_id,
            models.Notification.type == "digest",
            models.Notification.channel == "email",
            models.Notification.status == "deferred",
            models.Notification.outbox_id.is_(None),
            models.Notification.meta["marker"].astext == "true",
            models.Notification.meta["deferred_at"].astext >= start.isoformat(),
            models.Notification.meta["deferred_at"].astext
            < (start + timedelta(days=1)).isoformat(),
        )
        .limit(1)
    )
    if marker is None:
        session.add(
            models.Notification(
                user_id=user_id,
                type="digest",
                channel="email",
                status="deferred",
                meta={"reason": "budget", "deferred_at": now.isoformat(), "marker": True},
            )
        )


def send_daily_digests(
    session: Session,
    *,
    now: datetime | None = None,
    metrics: email_outbox.DeliveryMetrics | None = None,
    deadline: float | None = None,
) -> dict:
    metrics = metrics if metrics is not None else email_outbox.DeliveryMetrics()
    delivery_now = now
    now = as_utc(now or datetime.now(timezone.utc))
    budget = EmailBudget.for_step(session, now)

    result = {"sent": 0, "failed": 0, "skipped_capped": 0, "skipped_empty": 0, "skipped_budget": 0}
    picks = _HackathonPicks(session, now)

    readers = [user.id for user in _digest_readers(session, now)]
    budget_exhausted = False
    for index, user_id in enumerate(readers):
        if deadline is not None and monotonic() >= deadline:
            metrics.stopped_early = 1
            metrics.remaining = len(readers) - index
            break
        metrics.recipients_processed += 1
        try:
            # Sender-only advisory lock also serializes company/search selection;
            # ordinary authenticated requests retain their concurrent key-share lock.
            user = lock_recipient(session, user_id)
            if user is None:
                continue
            collect_programme_watch_changes(session, user, now)
            if not wants(user, "daily_digest"):
                continue
            if _already_sent_today(session, user.id, "digest", now):
                result["skipped_capped"] += 1
                continue
            if budget_exhausted or not budget.can_send("digest"):
                _mark_digest_budget_deferral(session, user.id, now)
                budget.deferred += 1
                metrics.deferred_budget += 1
                result["skipped_budget"] += 1
                continue

            draft = compose_daily_digest(
                session,
                user,
                now,
                picks,
                include_recommendations=bool(can(session, user, "daily_digest")),
            )
            if draft.empty:
                result["skipped_empty"] += 1
                continue

            meta = {
                "opportunity_ids": [o.id for o in draft.opportunities],
                "hackathon_ids": [o.id for o in draft.hackathons],
                "reasons": draft.reasons,
                "reader_profile": reader_profile_summary(user),
                **announcement_meta([*draft.opportunities, *draft.hackathons], "digest"),
                **(
                    {"programme_slugs": [u.meta["programme_slug"] for u in draft.programme_updates]}
                    if draft.programme_updates
                    else {}
                ),
            }
            attempted_before = metrics.attempted
            deferred_before = metrics.deferred_budget
            sent = email_outbox.send(
                session,
                send_email,
                user.email,
                draft.subject,
                draft.html,
                draft.text,
                kind="digest",
                identity=now.date().isoformat(),
                user_id=user.id,
                headers=list_unsubscribe_headers(user.id, "daily_digest"),
                receipts=[{"meta": meta}],
                effects={
                    "emailed_notification_ids": [
                        i for u in draft.programme_updates for i in u.notification_ids
                    ]
                },
                now=delivery_now,
                metrics=metrics,
            )
            budget.sent += metrics.attempted - attempted_before
            if sent:
                result["sent"] += 1
            elif metrics.deferred_budget > deferred_before:
                # A parallel worker can exhaust the shared budget mid-selection.
                budget_exhausted = True
                budget.deferred += 1
                result["skipped_budget"] += 1
            else:
                result["failed"] += 1
        except Exception:
            session.rollback()
            metrics.selector_errors += 1
            result["failed"] += 1
            continue
        finally:
            session.commit()

    budget.log()
    return result


def send_company_alerts(
    session: Session,
    *,
    now: datetime | None = None,
    instant_only: bool = False,
    metrics: email_outbox.DeliveryMetrics | None = None,
) -> dict:
    delivery_now = now
    now = now or datetime.now(timezone.utc)
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    budget = EmailBudget.for_step(session, now)
    result = {
        "sent": 0,
        "failed": 0,
        "skipped_not_eligible": 0,
        "skipped_capped": 0,
        "skipped_already_alerted": 0,
        "skipped_empty": 0,
    }
    users = session.scalars(
        select(models.User).where(
            *recipient_filters(),
            select(models.DreamCompany.id)
            .where(models.DreamCompany.user_id == models.User.id)
            .exists(),
        )
    ).all()
    for user in users:
        if metrics is not None:
            metrics.recipients_processed += 1
        user_id = user.id
        try:
            user = lock_recipient(session, user_id)
            if user is None:
                continue
            if not user.email or not wants(user, "instant_alerts"):
                result["skipped_not_eligible"] += 1
                continue
            instant = can(session, user, "instant_alerts")
            if instant_only and not instant:
                result["skipped_not_eligible"] += 1
                continue
            if not instant and _already_sent_today(session, user_id, "instant_alert", now):
                result["skipped_capped"] += 1
                continue
            follow_query = (
                select(models.DreamCompany.id)
                .where(models.DreamCompany.user_id == user_id)
                .order_by(models.DreamCompany.created_at.asc(), models.DreamCompany.id.asc())
            )
            limit = can(session, user, "dream_companies_limit")
            if limit is not None:
                follow_query = follow_query.limit(limit)
            rows = session.execute(
                select(models.DreamCompany, models.Opportunity, models.Company)
                .options(joinedload(models.Opportunity.company))
                .select_from(models.DreamCompany)
                .join(
                    models.Opportunity,
                    models.Opportunity.company_id == models.DreamCompany.company_id,
                )
                .join(models.Company, models.Company.id == models.DreamCompany.company_id)
                .where(
                    models.DreamCompany.id.in_(follow_query),
                    models.Opportunity.status == "active",
                    models.Opportunity.is_hidden.is_not(True),
                    models.Opportunity.closed_at.is_(None),
                    exclude_stale_opportunities(now),
                    exclude_experienced_only_opportunities(),
                    exclude_school_only_opportunities(),
                    exclude_closed_competitions(),
                    or_(models.Opportunity.deadline.is_(None), models.Opportunity.deadline >= now),
                    listing_window(now - COMPANY_ALERT_LOOKBACK),
                    models.Opportunity.first_seen_at <= now,
                    listing_window(models.DreamCompany.created_at, inclusive=False),
                    followed_company_match(),
                )
                .order_by(
                    models.DreamCompany.created_at.asc(),
                    models.DreamCompany.id.asc(),
                    models.Opportunity.first_seen_at.desc(),
                    models.Opportunity.id.desc(),
                )
            ).all()
            groups: dict[int, CompanyAlertGroup] = {}
            candidates = [opportunity for _, opportunity, _ in rows]
            # Company and instant share this sender: at most two identity
            # queries per reader per run, never a query per listing.
            # Accepted receipts and outstanding intents reserve roles. Expired
            # receipts release them, so an eligible listing can be selected again.
            sent_index = (
                load_sent_alert_index(
                    session,
                    user_id,
                    events=NEW_LISTING_EVENTS,
                    since=now - DIGEST_REPEAT_LOOKBACK,
                )
                if candidates
                else SentAlertIndex()
            )
            notified = sent_index.already_notified(candidates)
            selected = collapse_duplicates([o for o in candidates if o.id not in notified])
            result["skipped_already_alerted"] += sum(o.id in notified for o in candidates)
            details = {opportunity.id: (follow, company) for follow, opportunity, company in rows}
            for opportunity in selected:
                follow, company = details[opportunity.id]
                if company.id not in groups:
                    groups[company.id] = CompanyAlertGroup(company, list(follow.roles), [])
                groups[company.id].opportunities.append(opportunity)
            if not selected:
                result["skipped_empty"] += 1
                continue
            subject, html, text = render_company_alert(
                display_name=user.display_name,
                user_skills=user.skills,
                groups=list(groups.values()),
                unsub_url=unsubscribe_url(user_id, "instant_alerts"),
                now=now,
            )
            meta = announcement_meta(selected, "instant_alert")
            sent = email_outbox.send(
                session,
                send_email,
                user.email,
                subject,
                html,
                text,
                kind="instant_alert",
                identity=[meta["role_keys"], meta["version_keys"]],
                user_id=user_id,
                headers=list_unsubscribe_headers(user_id, "instant_alerts"),
                receipts=[
                    {"opportunity_id": o.id, "meta": announcement_meta([o], "instant_alert")}
                    for o in selected
                ],
                now=delivery_now,
                metrics=metrics,
            )
            if sent:
                budget.record_sent()
            result["sent" if sent else "failed"] += 1
        except Exception:
            session.rollback()
            if metrics is not None:
                metrics.selector_errors += 1
            result["failed"] += 1
        finally:
            session.commit()
    budget.log()
    return result


def send_instant_alerts(
    session: Session,
    *,
    now: datetime | None = None,
    metrics: email_outbox.DeliveryMetrics | None = None,
) -> dict:
    return send_company_alerts(session, now=now, instant_only=True, metrics=metrics)


def send_closing_soon_alerts(
    session: Session,
    *,
    now: datetime | None = None,
    within_days: int = 3,
    metrics: email_outbox.DeliveryMetrics | None = None,
) -> dict:
    metrics = metrics if metrics is not None else email_outbox.DeliveryMetrics()
    delivery_now = now
    now = now or datetime.now(timezone.utc)
    budget = EmailBudget.for_step(session, now)
    cutoff = now + timedelta(days=within_days)
    result = {"users_notified": 0, "opportunities": 0, "failed": 0, "deferred": 0}
    breaker = load_closure_notice_breaker(session, now)

    for user in session.scalars(select(models.User).where(*recipient_filters())).all():
        metrics.recipients_processed += 1
        try:
            user = lock_recipient(session, user.id)
            if user is None:
                continue
            # Serialize only this worker across scheduler retries. Keep the shared
            # recipient lock (never FOR UPDATE) so browsing is not serialized.
            if not session.scalar(
                select(
                    func.pg_try_advisory_xact_lock(
                        func.hashtext("saved_listing_notices"), func.hashtext(str(user.id))
                    )
                )
            ):
                continue
            pending = collect_saved_listing_changes(session, user, now, breaker=breaker)
            reserved = email_outbox.reserved_notification_ids(session, user.id)
            pending = [(row, o) for row, o in pending if row.id not in reserved]
            if not wants(user, "closing_soon"):
                continue

            opportunities = list(
                session.scalars(
                    select(models.Opportunity)
                    .options(joinedload(models.Opportunity.company))
                    .join(
                        models.Bookmark,
                        models.Bookmark.opportunity_id == models.Opportunity.id,
                    )
                    .where(
                        models.Bookmark.user_id == user.id,
                        models.Bookmark.status == "saved",
                        models.Opportunity.status == "active",
                        # A listing confirmed closed keeps status 'active' through its
                        # grace period, so status alone would still remind about it.
                        # is_hidden is deliberately not filtered: it is the long-tail /
                        # premium-visibility flag, not moderation, and a member who
                        # saved such a listing should still be reminded.
                        models.Opportunity.closed_at.is_(None),
                        exclude_stale_opportunities(now),
                        # Only a deadline the source states: an inferred or unknown
                        # date must not be emailed as "closes in N days".
                        models.Opportunity.deadline_confidence == "explicit",
                        # Same cut-off as everywhere else: deadline <= now has passed.
                        models.Opportunity.deadline > now,
                        models.Opportunity.deadline <= cutoff,
                    )
                    .order_by(models.Opportunity.deadline.asc(), models.Opportunity.id.asc())
                ).all()
            )
            notified = already_notified(
                session,
                user.id,
                opportunities,
                events={"closing_soon"},
                since=datetime.min.replace(tzinfo=timezone.utc),
            )
            opportunities = collapse_duplicates([o for o in opportunities if o.id not in notified])
            safety = [o for row, o in pending if row.type == "saved_safety"]
            closed = [o for row, o in pending if row.type == "saved_closed"]
            if not opportunities and not pending:
                continue

            unsub_url = unsubscribe_url(user.id, "closing_soon")
            subject, html = _render_closing_soon(
                opportunities,
                now,
                unsub_url,
                display_name=user.display_name,
                safety=safety,
                closed=closed,
            )
            text = _render_closing_soon_text(
                opportunities,
                unsub_url,
                display_name=user.display_name,
                now=now,
                safety=safety,
                closed=closed,
            )
            meta = announcement_meta(opportunities, "closing_soon")
            pending_ids = [row.id for row, _ in pending]
            receipts = [
                {"opportunity_id": o.id, "meta": announcement_meta([o], "closing_soon")}
                for o in opportunities
            ]
            if not opportunities:
                receipts = [
                    {"type": "saved_listing_notice", "meta": {"notification_ids": pending_ids}}
                ]
            deferred_before = metrics.deferred_budget
            sent = email_outbox.send(
                session,
                send_email,
                user.email,
                subject,
                html,
                text,
                kind="closing_soon",
                identity=[meta, pending_ids],
                user_id=user.id,
                headers=list_unsubscribe_headers(user.id, "closing_soon"),
                receipts=receipts,
                effects={"emailed_notification_ids": pending_ids},
                now=delivery_now,
                metrics=metrics,
            )
            if sent:
                budget.record_sent()
                result["users_notified"] += 1
                result["opportunities"] += len(opportunities) + len(pending)
            elif metrics.deferred_budget > deferred_before:
                budget.deferred += 1
                result["deferred"] += 1
            else:
                result["failed"] += 1
        except Exception:
            session.rollback()
            metrics.selector_errors += 1
            result["failed"] += 1
            continue
        finally:
            session.commit()

    breaker.log_held()
    budget.log()
    return result
