"""Priority, freshness, and reserve rules for the durable email outbox."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, or_

from core.models import EmailOutbox


@dataclass(frozen=True)
class KindPolicy:
    priority: int = 0
    max_age: timedelta | None = None
    same_utc_day: bool = False
    supersedes: bool = False

    def cutoff(self, now: datetime) -> datetime | None:
        if self.same_utc_day:
            return utc_midnight(now)
        if self.max_age is not None:
            return now - self.max_age
        return None


TRANSACTIONAL = KindPolicy()
ALERT = KindPolicy(2, max_age=timedelta(hours=72))
POLICIES = {
    "transactional": TRANSACTIONAL,
    "account_deleted": TRANSACTIONAL,
    "billing_reconciliation": TRANSACTIONAL,
    "report_intake": TRANSACTIONAL,
    "report_resolution": TRANSACTIONAL,
    "report_reminder": TRANSACTIONAL,
    "waitlist": TRANSACTIONAL,
    "subscription_activated": TRANSACTIONAL,
    "subscription_payment_failed": TRANSACTIONAL,
    "closing_soon": KindPolicy(1, max_age=timedelta(hours=24)),
    "instant_alert": ALERT,
    "saved_search_alert": ALERT,
    "digest": KindPolicy(3, same_utc_day=True, supersedes=True),
    "weekly_report": KindPolicy(4, max_age=timedelta(days=7), supersedes=True),
}
PRIORITY_NAMES = ("transactional", "urgent", "alerts", "digest", "weekly_report")
PROVIDER_GROUPS = ("account", "alerts", "alerts", "digest", "digest")


def provider_group(kind: str) -> str:
    return PROVIDER_GROUPS[POLICIES.get(kind, TRANSACTIONAL).priority]


def utc_midnight(now: datetime) -> datetime:
    current = (
        now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    )
    return current.replace(hour=0, minute=0, second=0, microsecond=0)


def priority_expression():
    return case(
        {kind: policy.priority for kind, policy in POLICIES.items() if policy.priority},
        value=EmailOutbox.kind,
        else_=0,
    )


def reserve_for(kind: str, *, digest_reserve: int, alert_reserve: int) -> int:
    priority = POLICIES.get(kind, TRANSACTIONAL).priority
    if priority >= 3:
        return digest_reserve
    return alert_reserve if priority == 2 else 0


def expirable():
    return (EmailOutbox.status == "queued") & EmailOutbox.uncertain_since.is_(None)


def expired_expression(now: datetime):
    return or_(
        *[
            (EmailOutbox.kind == kind) & (EmailOutbox.created_at < cutoff)
            for kind, policy in POLICIES.items()
            if (cutoff := policy.cutoff(now)) is not None
        ]
    )


def is_expired(row: EmailOutbox, now: datetime) -> bool:
    cutoff = POLICIES.get(row.kind, TRANSACTIONAL).cutoff(now)
    return (
        row.status == "queued"
        and row.uncertain_since is None
        and cutoff is not None
        and row.created_at < cutoff
    )
