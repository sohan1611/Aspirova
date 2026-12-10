"""Per-step display snapshot of the durable application email attempt budget.

All Resend HTTP mail shares 85 slots; Supabase Auth SMTP remains outside the
application's send path with 15 slots of headroom. Digests leave 10 slots for
other kinds. The authoritative concurrent check lives in email_outbox.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, union_all
from sqlalchemy.orm import Session

from core import models
from core.config import get_settings
from core.email_policy import reserve_for, utc_midnight as utc_midnight

logger = logging.getLogger(__name__)


def sent_today(session: Session, now: datetime) -> int:
    """Read the daily quota row, counting history once to seed a missing day.

    Every send reserves its slot and writes its attempt in one transaction.
    Once that day's reservation exists, it also survives deletion of attempts
    or receipts. New successful email receipts all have an outbox_id.
    """
    start = utc_midnight(now)
    end = start + timedelta(days=1)
    events = union_all(
        select(models.EmailAttempt.outbox_id.label("id")).where(
            models.EmailAttempt.started_at >= start,
            models.EmailAttempt.started_at < end,
        ),
        select(models.Notification.id).where(
            models.Notification.channel == "email",
            models.Notification.status == "sent",
            models.Notification.outbox_id.is_(None),
            models.Notification.sent_at >= start,
            models.Notification.sent_at < end,
        ),
    ).subquery()
    reservations = (
        select(models.EmailBudgetDay.used)
        .where(models.EmailBudgetDay.day == start.date())
        .scalar_subquery()
    )
    history = select(func.count()).select_from(events).scalar_subquery()
    return session.scalar(select(func.coalesce(reservations, history))) or 0


@dataclass
class EmailBudget:
    """Snapshot once per worker step, then account locally without queries."""

    sent_today: int
    budget: int
    digest_reserve: int
    alert_reserve: int = 3
    sent: int = 0
    deferred: int = 0

    @classmethod
    def for_step(cls, session: Session, now: datetime) -> "EmailBudget":
        settings = get_settings()
        return cls(
            sent_today(session, now),
            settings.email_daily_budget,
            settings.email_digest_reserve,
            settings.email_alert_reserve,
        )

    def remaining(self) -> int:
        return max(0, self.budget - self.sent_today - self.sent)

    def can_send(self, kind: str) -> bool:
        return self.remaining() > reserve_for(
            kind, digest_reserve=self.digest_reserve, alert_reserve=self.alert_reserve
        )

    def record_sent(self) -> None:
        self.sent += 1

    def log(self) -> None:
        logger.info(
            "email budget: sent_today=%d budget=%d remaining=%d deferred=%d",
            self.sent_today,
            self.budget,
            self.remaining(),
            self.deferred,
        )
