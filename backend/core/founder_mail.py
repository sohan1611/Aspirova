"""Daily outbox limits for public submissions that notify the founder."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.email_outbox import dedupe_key, utcnow
from core.email_policy import utc_midnight
from core.models import EmailOutbox

FOUNDER_MAIL_PER_DAY = 10


def can_queue_founder_mail(db: Session, kind: str) -> bool:
    # Keep the count and enqueue in one transaction, including the first row of the day.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(kind, 703))))
    count = db.scalar(
        select(func.count(EmailOutbox.id)).where(
            EmailOutbox.kind == kind, EmailOutbox.created_at >= utc_midnight(utcnow())
        )
    )
    return count < FOUNDER_MAIL_PER_DAY


def waitlist_queued_today(db: Session, recipient: str, identity: str) -> bool:
    return (
        db.scalar(
            select(EmailOutbox.id).where(
                EmailOutbox.dedupe_key == dedupe_key(recipient, "waitlist", identity),
                EmailOutbox.created_at >= utc_midnight(utcnow()),
            )
        )
        is not None
    )
