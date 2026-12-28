"""The daily digest, plus the helpers every notification sender shares.

The daily digest excludes prior company alerts from its per-user
opportunity list and appends shared hackathon picks. Legacy hackathon opt-outs
suppress those picks. Each digest covers listings first seen since the
reader's previous digest, never repeats what their last week of digests
carried, and only carries listings that are still open; preview_daily_digest
renders the same selection without sending or recording it.

Other senders live beside this module and import ``send_email``, ``wants``
and ``already_sent_today`` from it: company alerts (pipeline.company_alerts),
closing-soon alerts (pipeline.closing_soon_alerts), saved-search alerts and
the weekly report. All entitlements use can(), and sent notification rows
provide deduplication.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import cached_property
from time import monotonic

from sqlalchemy import case, func, insert, literal, or_, select, union_all
from sqlalchemy.orm import Session, joinedload, load_only

from core.opportunity_filters import (
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    followed_company_match,
    preferred_country_rank,
    student_rank_expression,
)
from core import models
from core.alert_identity import (
    NEW_LISTING_EVENTS,
    SentAlertIndex,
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
from core.digest_consent import digest_answer, wants_digest, with_keep_question
from core.email_budget import EmailBudget, utc_midnight
from core.email_components import (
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
from pipeline.digest_roles import RolePool, digest_open_filters
from pipeline.hackathon_picks import HACKATHON_DIGEST_SIZE, hackathon_digest_opportunities
from pipeline.programme_watch_notifications import (
    ProgrammeWatchUpdate,
    collect_programme_watch_changes,
    programme_watch_updates,
    programme_watch_user_ids,
    render_programme_watch_updates,
)


def wants(user: models.User, key: str) -> bool:
    prefs = user.notification_prefs
    return not isinstance(prefs, dict) or prefs.get(key) is not False


logger = logging.getLogger(__name__)

DIGEST_GENERIC_SAMPLE_SIZE = 5
DIGEST_PROFILE_SHORTLIST_SIZE = 60
DIGEST_GENERIC_COUNTRY = "IN"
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


def already_sent_today(session: Session, user_id, notification_type: str, now: datetime) -> bool:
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
                models.Notification.user_id == user_id, *_sent_today_filters(notification_type, now)
            )
            .limit(1)
        )
        is not None
    )


def _sent_today_filters(notification_type: str, now: datetime) -> tuple:
    return (
        models.Notification.type == notification_type,
        models.Notification.channel == "email",
        models.Notification.status == "sent",
        models.Notification.sent_at >= utc_midnight(now),
        models.Notification.sent_at < utc_midnight(now) + timedelta(days=1),
    )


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
                exclude_listing_conflicts(),
                *digest_open_filters(now),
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
    roles: RolePool | None = None,
) -> list[models.Opportunity]:
    """Recent student roles, one per company. A run shares one pool between readers."""
    roles = roles or RolePool(session, now, since)
    return roles.pick(since, limit, exclude_ids, country)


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
        models.Opportunity.eligibility_facts,
    )
    base_filters = [
        models.Opportunity.status == "active",
        listing_window(since),
        exclude_stale_opportunities(now),
        exclude_listing_conflicts(),
        *digest_open_filters(now),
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
        # Shared the same way: the roles every reader's suggestions are ranked from.
        self.roles = RolePool(session, now, now - DIGEST_WINDOW_MAX)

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


@dataclass
class _DigestContext:
    """The facts every selection step needs about the one digest being built.

    It also holds the reader's sent-alert lookup, loaded once, on first use.
    """

    session: Session
    user: models.User
    now: datetime
    since: datetime
    recent_ids: frozenset[int]
    _sent_index: SentAlertIndex | None = None

    def unannounced(self, candidates: list[models.Opportunity]) -> list[models.Opportunity]:
        """Drop the candidates this reader was already told about."""
        if not candidates:
            return []
        # At most two identity queries per reader for the entire composition,
        # shared by followed-company, generic and hackathon candidate checks.
        # The digest window history retains its single separate existing query.
        if self._sent_index is None:
            self._sent_index = load_sent_alert_index(
                self.session,
                self.user.id,
                events=NEW_LISTING_EVENTS,
                since=self.now - DIGEST_REPEAT_LOOKBACK,
            )
        notified = self._sent_index.already_notified(candidates)
        return [o for o in candidates if o.id not in notified]


def _has_eligibility_inputs(user: models.User, profile: dict, has_profile: bool) -> bool:
    """Whether the reader told us anything a listing's requirements can be checked against."""
    has_eligibility_details = any(
        profile.get(key) for key in ("stage", "degree", "work_authorization")
    )
    return bool(
        has_profile
        or has_eligibility_details
        or user.college
        or user.graduation_year is not None
        or chosen_country(profile)
    )


def _rank_with_profile(
    context: _DigestContext,
    country: str,
    followed_roles: set[str],
    opportunities: list[models.Opportunity],
    hackathons: list[models.Opportunity],
) -> tuple[list[models.Opportunity], list[models.Opportunity], dict[int, dict]]:
    """Order the roles: followed companies, then profile matches, then the fallback.

    Returns every role in that order, for the caller to cut to the digest's size;
    the hackathons; and the reason for each profile match by listing id. Roles
    the reader's profile rules out are gone from both lists.
    """
    matched, profile_evidence, blocked_roles = _profile_recent_opportunities(
        context.session, context.user, context.since, context.now, context.recent_ids, country
    )
    opportunities = [o for o in opportunities if role_key(o) not in blocked_roles]
    hackathons = [o for o in hackathons if role_key(o) not in blocked_roles]
    followed = [o for o in opportunities if role_key(o) in followed_roles]
    slots = DIGEST_GENERIC_SAMPLE_SIZE - len(followed)
    followed_keys = {role_key(o) for o in followed}
    matched = context.unannounced([o for o in matched if role_key(o) not in followed_keys])[:slots]
    profile_reasons = _profile_pick_reasons(
        context.session, context.user, matched, profile_evidence
    )
    matched = [o for o in matched if o.id in profile_reasons]
    matched_keys = {role_key(o) for o in matched}
    fallback = [o for o in opportunities if role_key(o) not in followed_keys | matched_keys]
    return [*followed, *matched, *fallback], hackathons, profile_reasons


def _role_reasons(
    user: models.User,
    opportunities: list[models.Opportunity],
    hackathons: list[models.Opportunity],
    followed_roles: set[str],
    profile_reasons: dict[int, dict],
) -> dict:
    """One reason per role. A role in both sections keeps the reason it got first."""
    reasons: dict = {}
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
        reasons.setdefault(key, reason)
    return reasons


def _reason_snapshot(
    user: models.User, mailed: list[models.Opportunity], role_reasons: dict
) -> dict[str, dict]:
    """The reason and position of each mailed listing, by listing id."""
    snapshot: dict[str, dict] = {}
    for position, opportunity in enumerate(mailed, start=1):
        reason = role_reasons[role_key(opportunity)]
        # Collapse may have replaced a crawler copy. Snapshot the actual mailed
        # row and its source evidence, while retaining the reason for the role.
        snapshot[str(opportunity.id)] = {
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
    return snapshot


def _digest_subject(draft: DigestDraft) -> str:
    """The subject line for what the digest carries. Programme updates always win."""
    has_jobs = any(o.category not in _HACKATHON_CATEGORIES for o in draft.opportunities)
    has_hackathons = bool(draft.hackathons) or any(
        o.category in _HACKATHON_CATEGORIES for o in draft.opportunities
    )
    if draft.programme_updates:
        return DAILY_DIGEST_SUBJECT
    if has_jobs and has_hackathons:
        return COMBINED_DIGEST_SUBJECT
    if has_hackathons:
        return HACKATHON_DIGEST_SUBJECT
    return DAILY_DIGEST_SUBJECT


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
    context = _DigestContext(session, user, now, since, history.recent_ids)

    # Positional arguments on purpose: tests replace these selectors with
    # (session, user_id, *args) stubs.

    # Reopened rows may pass the recent-ID guard; identity versions decide
    # whether this particular reader has already seen the reopening.
    opportunities = context.unannounced(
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
        opportunities = context.unannounced(
            _generic_recent_opportunities(
                session,
                since,
                DIGEST_GENERIC_SAMPLE_SIZE,
                now,
                history.recent_ids,
                country,
                picks.roles,
            )
        )
    job_ids = {o.id for o in opportunities}
    hackathons = (
        context.unannounced(
            [o for o in picks.for_reader(history.recent_ids) if o.id not in job_ids]
        )
        if include_recommendations and wants(user, "hackathon_digest")
        else []
    )
    # Preserve the old send gate: a profile match cannot create a digest that
    # the followed/generic/hackathon/watch paths would not have sent today.
    programme_updates = programme_watch_updates(session, user, now)
    had_legacy_content = bool(opportunities or hackathons or programme_updates)
    has_profile = bool(profile.get("interests") or profile.get("divisions") or reader_skills(user))
    if _has_eligibility_inputs(user, profile, has_profile):
        opportunities = [o for o in opportunities if not eligibility_for(o, user).excluded]
        hackathons = [o for o in hackathons if not eligibility_for(o, user).excluded]
    profile_reasons: dict[int, dict] = {}
    if include_recommendations and has_profile and had_legacy_content:
        # Roles at followed companies are never cut, so matches only fill free slots.
        followed_count = sum(role_key(o) in followed_roles for o in opportunities)
        if followed_count < DIGEST_GENERIC_SAMPLE_SIZE:
            ranked, hackathons, profile_reasons = _rank_with_profile(
                context, country, followed_roles, opportunities, hackathons
            )
            opportunities = ranked[:DIGEST_GENERIC_SAMPLE_SIZE]
    role_reasons = _role_reasons(user, opportunities, hackathons, followed_roles, profile_reasons)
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
    draft.reasons = _reason_snapshot(user, [*opportunities, *hackathons], role_reasons)
    draft.subject = _digest_subject(draft)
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


def _mark_digest_budget_deferrals(session: Session, user_ids: list, now: datetime) -> None:
    """Give readers the budget could not reach first place on the next day, in one statement."""
    # These rows have no sent_at or outbox_id, so only the digest fairness ledger
    # sees them as delivery data. The lock is lock_recipient's: it skips a reader
    # whose account is being deleted.
    start = utc_midnight(now)
    marked = (
        select(models.Notification.id)
        .where(
            models.Notification.user_id == models.User.id,
            models.Notification.type == "digest",
            models.Notification.channel == "email",
            models.Notification.status == "deferred",
            models.Notification.outbox_id.is_(None),
            models.Notification.meta["marker"].astext == "true",
            models.Notification.meta["deferred_at"].astext >= start.isoformat(),
            models.Notification.meta["deferred_at"].astext
            < (start + timedelta(days=1)).isoformat(),
        )
        .exists()
    )
    meta = {"reason": "budget", "deferred_at": now.isoformat(), "marker": True}
    session.execute(
        insert(models.Notification).from_select(
            ["user_id", "type", "channel", "status", "meta"],
            select(
                models.User.id,
                literal("digest"),
                literal("email"),
                literal("deferred"),
                literal(meta, models.Notification.meta.type),
            )
            .where(models.User.id.in_(user_ids), *recipient_filters(), ~marked)
            .with_for_update(read=True, key_share=True, skip_locked=True),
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

    # Three queries settle most readers of a run: at one lock and several round
    # trips each, 290 readers with nothing to send took 12 minutes.
    readers = [(user.id, wants_digest(user, now)) for user in _digest_readers(session, now)]
    watching = programme_watch_user_ids(session)
    capped = set(
        session.scalars(
            select(models.Notification.user_id).where(*_sent_today_filters("digest", now))
        )
    )
    over_budget: list = []
    budget_exhausted = False
    for index, (user_id, wanted) in enumerate(readers):
        if deadline is not None and monotonic() >= deadline:
            metrics.stopped_early = 1
            metrics.remaining = len(readers) - index
            break
        metrics.recipients_processed += 1
        # Only a watched programme can still need saving for these readers.
        if user_id not in watching:
            if not wanted:
                continue
            if user_id in capped:
                result["skipped_capped"] += 1
                continue
            if budget_exhausted or not budget.can_send("digest"):
                over_budget.append(user_id)
                continue
        try:
            # Sender-only advisory lock also serializes company/search selection;
            # ordinary authenticated requests retain their concurrent key-share lock.
            user = lock_recipient(session, user_id)
            if user is None:
                continue
            collect_programme_watch_changes(session, user, now)
            if not wants_digest(user, now):
                continue
            if already_sent_today(session, user.id, "digest", now):
                result["skipped_capped"] += 1
                continue
            if budget_exhausted or not budget.can_send("digest"):
                over_budget.append(user.id)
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
            html, text = with_keep_question(draft.html, draft.text, user, now)
            sent = email_outbox.send(
                session,
                send_email,
                user.email,
                draft.subject,
                html,
                text,
                kind="digest",
                identity=now.date().isoformat(),
                user_id=user.id,
                headers=list_unsubscribe_headers(user.id, "daily_digest"),
                receipts=[{"meta": meta}],
                effects={
                    "emailed_notification_ids": [
                        i for u in draft.programme_updates for i in u.notification_ids
                    ],
                    email_outbox.READER_AGREED: digest_answer(user) is True,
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

    if over_budget:
        _mark_digest_budget_deferrals(session, over_budget, now)
        session.commit()
        budget.deferred += len(over_budget)
        metrics.deferred_budget += len(over_budget)
        result["skipped_budget"] += len(over_budget)
    budget.log()
    return result
