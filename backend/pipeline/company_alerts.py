"""Company alerts: new listings at the companies a reader follows.

Alerts are grouped into one email per reader per run. Paid readers with the
``instant_alerts`` entitlement get them after each crawl
(``send_instant_alerts``) and on daily runs; free readers get at most one per
UTC day. A listing is alerted once: sent notification rows and the reader's
recent digests are excluded, and the shared daily email budget caps the run.
Entitlements go through ``can()``.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from core import email_outbox, models
from core.alert_identity import (
    NEW_LISTING_EVENTS,
    SentAlertIndex,
    announcement_meta,
    collapse_duplicates,
    listing_window,
    load_sent_alert_index,
)
from core.email_budget import EmailBudget
from core.gating import can
from core.mail_recipients import lock_recipient, recipient_filters
from core.opportunity_filters import (
    exclude_closed_competitions,
    exclude_experienced_only_opportunities,
    exclude_school_only_opportunities,
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    followed_company_match,
)
from core.unsubscribe import list_unsubscribe_headers, unsubscribe_url
from pipeline.company_alert_email import CompanyAlertGroup, render_company_alert
from pipeline.notifications import (
    DIGEST_REPEAT_LOOKBACK,
    already_sent_today,
    send_email,
    wants,
)

COMPANY_ALERT_LOOKBACK = timedelta(hours=72)


def send_company_alerts(
    session: Session,
    *,
    now: datetime | None = None,
    instant_only: bool = False,
    metrics: email_outbox.DeliveryMetrics | None = None,
) -> dict:
    metrics = metrics if metrics is not None else email_outbox.DeliveryMetrics()
    delivery_now = now
    now = now or datetime.now(timezone.utc)
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    budget = EmailBudget.for_step(session, now)
    result = {
        "sent": 0,
        "failed": 0,
        "deferred": 0,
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
            if not instant and already_sent_today(session, user_id, "instant_alert", now):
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
                    exclude_listing_conflicts(),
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
            deferred_before = metrics.deferred_budget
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
                result["sent"] += 1
            elif metrics.deferred_budget > deferred_before:
                budget.deferred += 1
                result["deferred"] += 1
            else:
                result["failed"] += 1
        except Exception:
            session.rollback()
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
