"""Closing-soon alerts: one email per reader about their saved listings.

A reader gets it when a saved listing's stated deadline falls within the next
few days (3 by default), or when a saved listing closed early or picked up a
safety warning. Saved-listing updates follow the ``closing_soon`` email
preference; in-app warnings stay on regardless. Sent notification rows
deduplicate, the shared daily email budget caps the run, and a closure-notice
breaker holds back a burst of closure notices after a bad crawl.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core import email_outbox, models
from core.alert_identity import already_notified, announcement_meta, collapse_duplicates
from core.config import get_settings
from core.email_budget import EmailBudget
from core.email_components import MUTED, greeting, opportunity_card, section
from core.email_templates import email_layout, text_footer
from core.mail_recipients import lock_recipient, recipient_filters
from core.opportunity_filters import exclude_listing_conflicts, exclude_stale_opportunities
from core.timeutil import as_utc
from core.unsubscribe import list_unsubscribe_headers, unsubscribe_url
from pipeline.notifications import send_email, wants
from pipeline.saved_listing_notifications import (
    collect_saved_listing_changes,
    load_closure_notice_breaker,
    pending_saved_event_filters,
    render_saved_notices,
    saved_change_filters,
)

CLOSING_SOON_REASON = (
    "You get this because you saved these listings. A deadline shown here, as its source states it, "
    "falls within the next 3 days; early closures and safety warnings are included too. "
    "Turn email off under Manage email preferences. In-app warnings stay on."
)


def render_closing_soon(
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
        footer_note=CLOSING_SOON_REASON,
    )
    return subject, html


def render_closing_soon_text(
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
            CLOSING_SOON_REASON,
            text_footer(unsub_url),
        ]
        if part
    )


def _due_soon_filters(now: datetime, cutoff: datetime) -> tuple:
    """Saved listings whose own stated deadline is close enough to remind about."""
    return (
        models.Bookmark.status == "saved",
        models.Opportunity.status == "active",
        # A listing confirmed closed keeps status 'active' through its
        # grace period, so status alone would still remind about it.
        # is_hidden is deliberately not filtered: it is the long-tail /
        # premium-visibility flag, not moderation, and a member who
        # saved such a listing should still be reminded.
        models.Opportunity.closed_at.is_(None),
        exclude_stale_opportunities(now),
        exclude_listing_conflicts(),
        # Only a deadline the source states: an inferred or unknown
        # date must not be emailed as "closes in N days".
        models.Opportunity.deadline_confidence == "explicit",
        # Same cut-off as everywhere else: deadline <= now has passed.
        models.Opportunity.deadline > now,
        models.Opportunity.deadline <= cutoff,
    )


def _candidate_ids(session: Session, now: datetime, cutoff: datetime) -> list:
    """Readers who may have something to hear about, in one query.

    Asking each reader separately took 16 minutes for 363 accounts, most of whom
    had saved nothing. This may name a reader who turns out to have no news, but
    every rule in the loop below must have its readers named here: a reader left
    out is never checked.
    """
    saved = (
        select(models.Bookmark.user_id)
        .join(models.Opportunity, models.Opportunity.id == models.Bookmark.opportunity_id)
        .where(or_(saved_change_filters(now), and_(*_due_soon_filters(now, cutoff))))
    )
    pending = select(models.Notification.user_id).where(*pending_saved_event_filters())
    return list(
        session.scalars(
            select(models.User.id).where(
                *recipient_filters(), models.User.id.in_(saved.union(pending))
            )
        )
    )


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

    for user_id in _candidate_ids(session, now, cutoff):
        metrics.recipients_processed += 1
        try:
            user = lock_recipient(session, user_id)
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
                    .where(models.Bookmark.user_id == user.id, *_due_soon_filters(now, cutoff))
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
            subject, html = render_closing_soon(
                opportunities,
                now,
                unsub_url,
                display_name=user.display_name,
                safety=safety,
                closed=closed,
            )
            text = render_closing_soon_text(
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
