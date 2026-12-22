"""Counts-only delivery health shared by the founder CLI and API."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.email_events import CLOUDFLARE_EVENT_PREFIX
from core.models import EmailOutbox, EmailWebhookEvent


def provider_health(session: Session, now: datetime) -> dict:
    since = now - timedelta(days=7)
    outbox = EmailOutbox
    provider = func.coalesce(outbox.effects["email_provider"].astext, "resend")
    fields = ("sent", "delivered", "bounced", "complained", "deferred", "uncertain")
    health = {name: dict.fromkeys(fields, 0) for name in ("resend", "cloudflare")}
    for name, *counts in session.execute(
        select(
            provider,
            func.count().filter(outbox.sent_at.is_not(None)),
            func.count().filter(outbox.delivery_status == "delivered"),
            func.count().filter(outbox.delivery_status == "bounced"),
            func.count().filter(outbox.delivery_status == "complained"),
            func.count().filter(outbox.effects["cloudflare_deferred"].astext == "true"),
            func.count().filter(outbox.uncertain_since.is_not(None), outbox.provider_id.is_(None)),
        )
        .where(outbox.created_at >= since)
        .group_by(provider)
    ):
        health[name].update(zip(fields, counts))
    cloudflare = EmailWebhookEvent.event_id.startswith(CLOUDFLARE_EVENT_PREFIX)
    last_cloudflare, last_resend = session.execute(
        select(
            func.max(EmailWebhookEvent.created_at).filter(cloudflare),
            func.max(EmailWebhookEvent.created_at).filter(~cloudflare),
        ).where(EmailWebhookEvent.created_at >= since)
    ).one()
    for name, timestamp in (("cloudflare", last_cloudflare), ("resend", last_resend)):
        health[name]["last_event_at"] = timestamp.isoformat() if timestamp is not None else None
    return health
