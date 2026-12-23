"""Postgres email queue. Commit an intent and a budgeted lease BEFORE any HTTP.

Only this module may authorize the email_client transport. The optional legacy
sender seam keeps offline rendering/worker tests independent of a provider SDK.
Receipts and cursor effects commit with acceptance, including on crash recovery.
"""

import hashlib
import json
import logging
import math
import random
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic

from sqlalchemy import case, func, literal, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from core import email_policy, models
from core.config import Settings, get_settings
from core.email_budget import sent_today, utc_midnight

SAFE_RETRY_WINDOW = timedelta(hours=23)  # Resend expires keys at 24 h; allow clock margin.
CLOUDFLARE_ACCOUNT_RETRY_DELAY = timedelta(minutes=15)
CLOUDFLARE_MAX_SHORT_THROTTLE_SECONDS = 15 * 60
CLOUDFLARE_CONFIGURATION_ERROR = "Cloudflare email credentials or sender are missing"
READER_AGREED = "reader_agreed"  # Effect set when the reader said yes to this email.
logger = logging.getLogger(__name__)
Sender = Callable[..., bool]
TERMINAL_FAILURES = ("failed", "dead")
Outbox = models.EmailOutbox


@dataclass
class DeliveryMetrics:
    attempted: int = 0
    sent: int = 0
    deferred_budget: int = 0
    failed_transient: int = 0
    failed_permanent: int = 0
    expired: int = 0
    superseded: int = 0
    selector_errors: int = 0
    recipients_processed: int = 0
    stopped_early: int = 0
    remaining: int = 0
    cloudflare_throttled: int = 0
    cloudflare_auth_failures: int = 0
    cloudflare_uncertain: int = 0
    cloudflare_configuration_errors: int = 0

    def __post_init__(self) -> None:
        self.cloudflare_digest_pause_until: datetime | None = None

    def counts(self) -> dict[str, int]:
        counts = asdict(self)
        if not self.cloudflare_configuration_errors:
            counts.pop("cloudflare_configuration_errors")
        return counts

    def systemic_failure(self) -> bool:
        return (
            self.attempted >= 3 and self.attempted == self.failed_transient + self.failed_permanent
        ) or (self.selector_errors >= 3 and self.selector_errors * 10 >= self.recipients_processed)


@dataclass
class ProviderResult:
    code: int | None = None
    message: str = "Provider response unavailable; acceptance uncertain"
    provider_id: str | None = None
    retry_after: str | None = None
    vendor_code: int | None = None
    uncertain: bool = True
    suppressed: bool = False
    hard_bounced: bool = False


@dataclass
class Submission:
    key: str
    payload: dict
    provider: str
    kind: str
    result: ProviderResult | None = None


current_submission: ContextVar[Submission | None] = ContextVar("email_submission", default=None)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def dedupe_key(recipient: str, kind: str, identity: object) -> str:
    value = json.dumps([recipient.strip().lower(), kind, identity], sort_keys=True, default=str)
    return "email/" + hashlib.sha256(value.encode()).hexdigest()


def _address_lock(session: Session, address: str) -> None:
    # Same lock order in workers and webhooks. Serializes suppression with HTTP,
    # so after a suppression commits no subsequent request can start for this address.
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(address, 702))))


def _supersedable():
    return or_(
        (Outbox.kind == "digest") & (Outbox.attempts == 0),
        Outbox.kind == "weekly_report",
    )


def _newer_intent_exists():
    newer = aliased(Outbox)
    return _supersedable() & (
        select(newer.id)
        .where(
            newer.recipient == Outbox.recipient,
            newer.kind == Outbox.kind,
            tuple_(newer.created_at, newer.id) > tuple_(Outbox.created_at, Outbox.id),
        )
        .exists()
    )


def _retire(session: Session, candidates, *, now: datetime) -> dict[str, int]:
    """Retire intents and their receipts together, without touching payloads."""
    candidates = candidates.where(email_policy.expirable()).cte("retiring_email")
    retired = (
        update(Outbox)
        .where(Outbox.id == candidates.c.id, email_policy.expirable())
        .values(
            status="suppressed",
            delivery_status=candidates.c.reason,
            last_error=case(
                (candidates.c.reason == "expired", "Email freshness window elapsed"),
                else_="Replaced by a newer email",
            ),
            updated_at=now,
        )
        .returning(Outbox.id, Outbox.kind, Outbox.delivery_status)
        .cte("retired_email")
    )
    # Preserve the budget metadata on digest deferrals for _digest_readers.
    receipts = (
        update(models.Notification)
        .where(models.Notification.outbox_id == retired.c.id)
        .values(
            status=case((retired.c.kind == "digest", "deferred"), else_="expired"),
            sent_at=None,
        )
        .cte("retired_email_receipts")
    )
    return dict(
        session.execute(
            select(retired.c.delivery_status, func.count())
            .group_by(retired.c.delivery_status)
            .add_cte(receipts)
        ).all()
    )


def expire_queued(session: Session, *, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    expired = email_policy.expired_expression(now)
    superseded = _newer_intent_exists()
    candidates = (
        select(Outbox.id, case((expired, "expired"), else_="superseded").label("reason"))
        .where(or_(expired, superseded))
        .order_by(Outbox.id)
        .with_for_update(of=Outbox, skip_locked=True)
    )
    return {"expired": 0, "superseded": 0, **_retire(session, candidates, now=now)}


def enqueue(
    session: Session,
    *,
    to: str,
    kind: str,
    identity: object,
    payload: dict,
    user_id: uuid.UUID | None = None,
    receipts: list[dict] | None = None,
    effects: dict | None = None,
    now: datetime | None = None,
    metrics: DeliveryMetrics | None = None,
) -> models.EmailOutbox:
    now = now or utcnow()
    address = to.strip().lower()
    key = dedupe_key(address, kind, identity)
    _address_lock(session, address)
    suppressed = session.get(models.EmailSuppression, address) is not None
    policy = email_policy.POLICIES.get(kind, email_policy.TRANSACTIONAL)
    while True:
        # Resend echoes this non-PII tag even if HTTP acceptance was lost.
        tags = [{"name": "outbox_key", "value": key.removeprefix("email/")}]
        row_id = session.scalar(
            insert(Outbox)
            .values(
                user_id=user_id,
                recipient=address,
                kind=kind,
                dedupe_key=key,
                payload={**payload, "tags": tags},
                effects=effects or {},
                status="suppressed" if suppressed else "queued",
                attempts=0,
                next_attempt_at=now,
                retryable=True,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(Outbox.id)
        )
        if row_id is not None:
            break
        existing = session.scalar(
            select(Outbox)
            .where(Outbox.dedupe_key == key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if policy.priority not in (1, 2) or existing.provider_id or existing.uncertain_since:
            return existing
        if email_policy.is_expired(existing, now):
            _expire_row(session, existing, now, metrics)
        if existing.status != "suppressed" or existing.delivery_status not in {
            "expired",
            "cancelled",
        }:
            return existing
        # A still-eligible alert can be composed again after a definite expiry or cancellation.
        reason = "after_expiry" if existing.delivery_status == "expired" else "after_cancellation"
        key = dedupe_key(address, kind, [key, reason, existing.id])
    if policy.supersedes:
        candidates = select(Outbox.id, literal("superseded").label("reason")).where(
            Outbox.recipient == address,
            Outbox.kind == kind,
            _supersedable(),
            tuple_(Outbox.created_at, Outbox.id) < (now, row_id),
        )
        counts = _retire(session, candidates, now=now)
        if metrics is not None:
            metrics.superseded += counts.get("superseded", 0)
    row = session.get(Outbox, row_id)
    for receipt in receipts or []:
        session.add(
            models.Notification(
                user_id=user_id,
                outbox_id=row.id,
                type=receipt.get("type", kind),
                opportunity_id=receipt.get("opportunity_id"),
                channel="email",
                status="suppressed" if suppressed else "queued",
                meta=receipt.get("meta"),
            )
        )
    session.flush()
    return row


def _receipt_status(session: Session, row: models.EmailOutbox, status: str) -> None:
    session.execute(
        update(models.Notification)
        .where(models.Notification.outbox_id == row.id)
        .values(status=status, sent_at=row.sent_at if status == "sent" else None)
    )


def suppress_address(session: Session, address: str, reason: str, now: datetime) -> None:
    """Suppress future sends under the recipient lock, including any pending intents."""
    session.execute(
        insert(models.EmailSuppression)
        .values(address=address, reason=reason, created_at=now)
        .on_conflict_do_nothing(index_elements=["address"])
    )
    for pending in session.scalars(
        select(Outbox)
        .where(
            Outbox.recipient == address,
            Outbox.provider_id.is_(None),
            Outbox.status.in_(["queued", "sending", "failed", "dead"]),
        )
        .with_for_update()
    ):
        pending.status = "suppressed"
        pending.updated_at = now
        _receipt_status(session, pending, "suppressed")


def _expire_row(
    session: Session, row: Outbox, now: datetime, metrics: DeliveryMetrics | None
) -> None:
    row.status = "suppressed"
    row.delivery_status = "expired"
    row.last_error = "Email freshness window elapsed"
    row.updated_at = now
    _receipt_status(session, row, "deferred" if row.kind == "digest" else "expired")
    if metrics is not None:
        metrics.expired += 1


def reserved_notification_ids(session: Session, user_id: uuid.UUID) -> set[int]:
    """In-app notices already owned by an immutable intent must not be recomposed."""
    # Expiry and supersession release notices for the next eligible composition.
    return {
        identity
        for effects in session.scalars(
            select(models.EmailOutbox.effects).where(
                models.EmailOutbox.user_id == user_id,
                or_(
                    models.EmailOutbox.status != "suppressed",
                    models.EmailOutbox.uncertain_since.is_not(None),
                ),
            )
        )
        for identity in effects.get("emailed_notification_ids", [])
    }


def _notices_cancelled(session: Session, row: models.EmailOutbox, now: datetime) -> bool:
    """Retain existing opt-out/unwatch/cleared-warning gates on queued payloads.

    A payload cannot be edited after an uncertain attempt. Cancel the intent
    instead of sending a notice that the original selector would now withhold.
    """
    from core.career_calendar import reminder_entries
    from core.programme_watches import programme_state

    notice_ids = row.effects.get("emailed_notification_ids", [])
    if not notice_ids:
        return False
    notices = session.scalars(
        select(models.Notification).where(
            models.Notification.id.in_(notice_ids),
            models.Notification.user_id == row.user_id,
        )
    ).all()
    programme_ids = {
        (notice.meta or {}).get("programme_id")
        for notice in notices
        if notice.type == "programme_watch"
    } - {None}
    listing_ids = {
        notice.opportunity_id
        for notice in notices
        if notice.type in {"saved_closed", "saved_safety"}
    } - {None}
    programmes = {}
    listings = {}
    if programme_ids:
        programmes = {
            programme.id: programme
            for programme in session.scalars(
                select(models.Programme)
                .join(models.ProgrammeWatch)
                .where(
                    models.Programme.id.in_(programme_ids),
                    models.Programme.is_active.is_(True),
                    models.ProgrammeWatch.user_id == row.user_id,
                )
            )
        }
    if listing_ids:
        listings = {
            item.id: item
            for item in session.execute(
                select(
                    models.Opportunity.id,
                    models.Opportunity.status,
                    models.Opportunity.closed_at,
                    models.Bookmark.status.label("bookmark_status"),
                )
                .join(models.Bookmark, models.Bookmark.opportunity_id == models.Opportunity.id)
                .where(
                    models.Bookmark.user_id == row.user_id, models.Opportunity.id.in_(listing_ids)
                )
            )
        }
    reminder_keys = set()
    if any(notice.type == "career_reminder" for notice in notices):
        # Unwatched, ticked, deleted, moved or switched off since it was queued.
        reminder_keys = {
            (entry.uid, entry.date_key)
            for entry in reminder_entries(session, session.get(models.User, row.user_id), now)
        }
    # A notice deleted since queueing took its content back with it.
    cancelled = len(notices) < len(set(notice_ids))
    for notice in notices:
        meta = notice.meta or {}
        valid = meta.get("email_pending") is not False
        if notice.type == "career_reminder":
            valid = valid and (meta.get("uid"), meta.get("date")) in reminder_keys
        elif notice.type == "programme_watch":
            programme = programmes.get(meta.get("programme_id"))
            state = programme_state(programme, now=now) if programme is not None else {}
            window = next((w for w in state.get("windows", []) if w["key"] == meta.get("key")), {})
            valid = valid and window.get("basis") == "official"
        elif notice.type in {"saved_closed", "saved_safety"}:
            opportunity = listings.get(notice.opportunity_id)
            valid = valid and opportunity is not None
            if valid and notice.type == "saved_safety":
                valid = opportunity.status == "withdrawn"
            elif valid:
                valid = (
                    opportunity.bookmark_status == "saved"
                    and opportunity.closed_at is not None
                    and opportunity.status != "withdrawn"
                )
        if not valid:
            cancelled = True
            notice.meta = {**meta, "email_pending": False}
    return cancelled


def _accepted(session: Session, row: models.EmailOutbox, provider_id: str, now: datetime) -> None:
    # All callers hold the row lock. Redelivery/replayed webhooks never add receipts.
    first_acceptance = row.sent_at is None
    row.status = "sent"
    row.provider_id = provider_id
    row.sent_at = row.sent_at or now
    # The provider's acceptance overrules an outcome we only decided locally.
    if row.delivery_status in {None, "cancelled", "expired", "superseded"}:
        row.delivery_status = "sent"
    if row.delivery_status in {"sent", "delivered"}:
        row.last_error = None
    row.updated_at = now
    row.lease_until = None
    row.lease_token = None
    _receipt_status(session, row, "sent")
    if not first_acceptance:
        return
    effects = row.effects
    notice_ids = effects.get("emailed_notification_ids")
    if notice_ids:
        for receipt in session.scalars(
            select(models.Notification).where(
                models.Notification.user_id == row.user_id,
                models.Notification.id.in_(notice_ids),
            )
        ):
            receipt.meta = {
                **(receipt.meta or {}),
                "email_pending": False,
                "emailed_at": now.isoformat(),
            }
    search_id = effects.get("saved_search_id")
    if search_id:
        search = session.get(models.SavedSearch, search_id)
        if search is not None and search.user_id == row.user_id:
            # Selection covered only through this cutoff, not through the later
            # outage recovery/webhook time. Never skip matches created meanwhile.
            cutoff = datetime.fromisoformat(
                effects.get("saved_search_cutoff", row.created_at.isoformat())
            )
            search.last_alerted_at = max(search.last_alerted_at or cutoff, cutoff)


def _retry_after_seconds(retry_after: str | None, now: datetime) -> float | None:
    if retry_after:
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                delay = (parsedate_to_datetime(retry_after) - now).total_seconds()
            except (ValueError, TypeError, OverflowError):
                return None
        if math.isfinite(delay):
            return delay
    return None


def backoff(number: int, retry_after: str | None, now: datetime) -> timedelta:
    seconds = min(3600, 30 * 2 ** min(number - 1, 8)) + random.uniform(0, 15)
    delay = _retry_after_seconds(retry_after, now)
    if delay is not None:
        seconds = max(seconds, delay)
    return timedelta(seconds=seconds)


def retry_is_safe(row: models.EmailOutbox, now: datetime) -> bool:
    if row.kind == "delivery_test":
        return False
    return row.uncertain_since is None or (
        row.effects.get("email_provider") != "cloudflare"
        and now < row.uncertain_since + SAFE_RETRY_WINDOW
    )


def _provider_for(row: Outbox, settings: Settings) -> str:
    if row.uncertain_since is not None:
        # Rows predating provider routing could only have used Resend.
        return row.effects.get("email_provider", "resend")
    if row.kind == "delivery_test":
        return "cloudflare"
    group = email_policy.provider_group(row.kind)
    if group == "digest" and not row.effects.get(READER_AGREED):
        # Cloudflare treats digests as newsletters: readers must have asked for them.
        return "resend"
    return "cloudflare" if group in settings.email_cloudflare_groups.split(",") else "resend"


@dataclass(frozen=True)
class _Lease:
    """What one committed attempt needs after its transaction has ended."""

    token: str
    number: int
    payload: dict
    key: str
    user_id: uuid.UUID | None
    kind: str
    prior_uncertainty: datetime | None
    provider: str


def _recipient_withdrew(
    row: models.EmailOutbox, user: models.User | None, search: models.SavedSearch | None
) -> bool:
    """Whether the account is gone, opted out, or removed the search behind this email."""
    preference = row.effects.get("preference_key")
    opted_out = (
        user is not None
        and preference
        and isinstance(user.notification_prefs, dict)
        and user.notification_prefs.get(preference) is False
    )
    search_removed = row.effects.get("saved_search_id") and (
        search is None or not search.alerts_enabled
    )
    return bool(user is None or user.deleted_at is not None or opted_out or search_removed)


def _cancel_notice(session: Session, row: models.EmailOutbox, now: datetime) -> None:
    row.status = "suppressed"
    row.delivery_status = "cancelled"
    row.updated_at = now
    row.last_error = "Cancelled because a notice was withdrawn or unwatched"
    _receipt_status(session, row, "suppressed")


def _settle_without_sending(
    session: Session,
    row: models.EmailOutbox,
    address: str,
    now: datetime,
    metrics: DeliveryMetrics | None,
) -> bool | None:
    """The result if this intent must not be attempted now, else None. Caller commits."""
    if row.provider_id is not None:
        # A recovered webhook/response is definitive even if an operator raced
        # with it while requeueing. Never submit an accepted message again.
        row.status = (
            "failed"
            if row.delivery_status in {"bounced", "complained", "failed", "suppressed"}
            else "sent"
        )
        return row.status == "sent"
    if row.status in {"sent", "dead", "failed", "suppressed"}:
        return row.status == "sent"
    if email_policy.is_expired(row, now):
        _expire_row(session, row, now, metrics)
        return False
    if row.status == "sending" and row.lease_until and row.lease_until > now:
        return False
    if row.next_attempt_at > now:
        return False
    if _notices_cancelled(session, row, now):
        _cancel_notice(session, row, now)
        return False
    if session.get(models.EmailSuppression, address):
        row.status = "suppressed"
        row.updated_at = now
        _receipt_status(session, row, "suppressed")
        return False
    return None


def _close_lost_attempt(session: Session, row: models.EmailOutbox, now: datetime) -> None:
    """Record a crashed worker's attempt as unknown once its lease has expired."""
    if row.status == "sending":
        previous = session.get(models.EmailAttempt, (row.id, row.attempts))
        if previous and previous.finished_at is None:
            previous.finished_at = now
            previous.outcome = "unknown"
            previous.message = "Worker lease expired; acceptance uncertain"


def _retire_if_exhausted(
    session: Session, row: models.EmailOutbox, attempt_limit: int, now: datetime
) -> bool:
    """Mark the intent dead once it is out of safe retries or attempts. Caller commits."""
    # Cloudflare uncertainty is settled separately, before applying the usual attempt cap.
    resend_expired = (
        row.uncertain_since is not None
        and row.effects.get("email_provider") != "cloudflare"
        and not retry_is_safe(row, now)
    )
    if not resend_expired and row.attempts < attempt_limit:
        return False
    row.status = "dead"
    row.last_error = (
        "Idempotency window exhausted; reconcile with provider before recovery"
        if resend_expired
        else "Maximum delivery attempts exhausted"
    )
    row.updated_at = now
    _receipt_status(session, row, "failed")
    return True


def _settle_cloudflare_uncertainty(session: Session, row: Outbox, now: datetime) -> bool:
    """Park an ambiguous send for reconciliation, or allow the one account retry."""
    retry_at = row.uncertain_since + CLOUDFLARE_ACCOUNT_RETRY_DELAY
    allow_retry = (
        email_policy.provider_group(row.kind) == "account"
        and row.kind != "delivery_test"
        and not row.effects.get("cloudflare_recovery_used")
    )
    if allow_retry and now >= retry_at:
        return False
    row.status = "queued" if allow_retry else "failed"
    row.retryable = allow_retry
    row.last_error = (
        "Cloudflare acceptance uncertain. Waiting for an email event before account retry."
        if allow_retry
        else "Cloudflare acceptance uncertain. Automatic retries stopped."
    )
    if allow_retry:
        row.next_attempt_at = retry_at
    row.updated_at = now
    row.lease_until = None
    row.lease_token = None
    _receipt_status(session, row, "failed")
    return True


def _defer_budget(
    session: Session,
    row: Outbox,
    now: datetime,
    metrics: DeliveryMetrics | None,
    *,
    retry_at: datetime | None = None,
) -> None:
    if row.kind == "delivery_test":
        row.status = "failed"
        row.retryable = False
        row.last_error = "Daily email budget reached"
        row.updated_at = now
        return
    row.status = "queued"
    row.next_attempt_at = retry_at if retry_at is not None else _next_utc_day(now)
    row.updated_at = now
    # Keep the historical deferral marker used by digest fairness ranking.
    for receipt in session.scalars(
        select(models.Notification).where(models.Notification.outbox_id == row.id)
    ):
        receipt.status = "deferred"
        receipt.meta = {
            **(receipt.meta or {}),
            "reason": "budget",
            "deferred_at": now.isoformat(),
        }
    if metrics is not None:
        metrics.deferred_budget += 1


def _next_utc_day(now: datetime) -> datetime:
    return utc_midnight(now) + timedelta(days=1)


def _reserve_budget(
    session: Session,
    row: models.EmailOutbox,
    settings: Settings,
    now: datetime,
    metrics: DeliveryMetrics | None,
) -> bool:
    """Take one of today's slots, or commit a deferral to tomorrow and return False.

    The caller holds the budget advisory lock.
    """
    reserve = email_policy.reserve_for(
        row.kind,
        digest_reserve=settings.email_digest_reserve,
        alert_reserve=settings.email_alert_reserve,
    )
    used = sent_today(session, now)
    if used >= max(0, settings.email_daily_budget - reserve):
        _defer_budget(session, row, now, metrics)
        session.commit()
        return False
    session.execute(
        insert(models.EmailBudgetDay)
        .values(day=utc_midnight(now).date(), used=used + 1)
        .on_conflict_do_update(index_elements=["day"], set_={"used": used + 1})
    )
    return True


def _commit_lease(
    session: Session, row: models.EmailOutbox, settings: Settings, now: datetime, provider: str
) -> _Lease:
    """Lease the row and commit it with its budget slot and attempt record."""
    prior_uncertainty = row.uncertain_since
    row.uncertain_since = prior_uncertainty or now
    row.attempts += 1
    row.effects = {
        **row.effects,
        "email_provider": provider,
        "attempt_providers": {
            **row.effects.get("attempt_providers", {}),
            str(row.attempts): provider,
        },
    }
    if provider == "cloudflare" and prior_uncertainty is not None:
        row.effects = {**row.effects, "cloudflare_recovery_used": True}
    row.status = "sending"
    row.lease_token = uuid.uuid4().hex
    row.lease_until = now + timedelta(seconds=settings.email_lease_seconds)
    row.updated_at = now
    lease = _Lease(
        token=row.lease_token,
        number=row.attempts,
        payload=row.payload,
        key=row.dedupe_key,
        user_id=row.user_id,
        kind=row.kind,
        prior_uncertainty=prior_uncertainty,
        provider=provider,
    )
    session.add(models.EmailAttempt(outbox_id=row.id, number=lease.number, started_at=now))
    session.commit()  # durability boundary: no provider call before this commit
    return lease


def _relock_leased(
    session: Session, row_id: int, address: str, lease: _Lease, now: datetime
) -> models.EmailOutbox | None:
    """Lock the recipient and row again, or end the transaction and return None.

    None means the user, the lease or the right to email this address was lost
    after the lease committed.
    """
    _address_lock(session, address)
    user = None
    # Deletion waits for this lock through the HTTP call and acceptance commit.
    if lease.user_id is not None:
        user = session.scalar(
            select(models.User)
            .where(models.User.id == lease.user_id)
            # Closing-soon payloads must also serialize with opt-out, unwatch
            # and checklist changes through submission. Auth KEY SHARE still fits.
            .with_for_update(read=True, key_share=lease.kind != "closing_soon")
            .execution_options(populate_existing=True)
        )
        if user is None or (user.deleted_at is not None and lease.kind != "account_deleted"):
            session.rollback()
            return None
    row = session.scalar(
        select(models.EmailOutbox)
        .where(models.EmailOutbox.id == row_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.lease_token != lease.token or row.status != "sending":
        session.commit()
        return None
    if session.get(models.EmailSuppression, address):
        row.status = "suppressed"
        _receipt_status(session, row, "suppressed")
        session.commit()
        return None
    if row.kind == "closing_soon" and (
        _recipient_withdrew(row, user, None) or _notices_cancelled(session, row, now)
    ):
        _cancel_notice(session, row, now)
        row.uncertain_since = lease.prior_uncertainty
        row.lease_token = None
        row.lease_until = None
        attempt = session.get(models.EmailAttempt, (row.id, lease.number))
        attempt.outcome = "cancelled"
        attempt.finished_at = now
        session.commit()
        return None
    return row


def _call_provider(
    sender: Sender, lease: _Lease, metrics: DeliveryMetrics | None
) -> ProviderResult:
    """Submit the leased payload once. Any exception means acceptance is uncertain."""
    payload = lease.payload
    submission = Submission(lease.key, payload, lease.provider, lease.kind)
    context_token = current_submission.set(submission)
    if metrics is not None:
        metrics.attempted += 1
    try:
        ok = sender(
            payload["to"][0],
            payload["subject"],
            payload.get("html", ""),
            payload["text"],
            **({"headers": payload["headers"]} if payload.get("headers") else {}),
        )
        # A boolean-only injected sender is supported for existing worker tests.
        return submission.result or ProviderResult(
            code=200 if ok else 503, provider_id=f"fake-{lease.key}" if ok else None
        )
    except Exception:
        # Never log exception text: provider errors can embed bodies/addresses/keys.
        return ProviderResult()
    finally:
        current_submission.reset(context_token)


def _record_result(
    session: Session,
    row: models.EmailOutbox,
    lease: _Lease,
    result: ProviderResult,
    *,
    attempt_limit: int,
    now: datetime,
    metrics: DeliveryMetrics | None,
) -> None:
    """Close the attempt and lease, then accept, requeue or fail. Caller commits."""
    attempt = session.get(models.EmailAttempt, (row.id, lease.number))
    attempt.finished_at = now
    attempt.vendor_code = row.last_code = result.vendor_code or result.code
    row.last_error = None if result.provider_id else result.message
    row.updated_at = now
    row.lease_token = None
    row.lease_until = None
    if result.hard_bounced:
        attempt.outcome = "permanent"
        attempt.message = row.last_error = result.message
        row.provider_id = result.provider_id
        row.uncertain_since = None
        row.status = "failed"
        row.delivery_status = "bounced"
        row.retryable = False
        _receipt_status(session, row, "failed")
        suppress_address(session, row.recipient, "bounced", now)
        if metrics is not None:
            metrics.failed_permanent += 1
        return
    if result.provider_id:
        if metrics is not None:
            metrics.sent += 1
        attempt.outcome = "sent"
        _accepted(session, row, result.provider_id, now)
        if lease.provider == "cloudflare":
            row.uncertain_since = None
        return
    if lease.provider == "cloudflare":
        _record_cloudflare_failure(
            session, row, lease, attempt, result, attempt_limit, now, metrics
        )
        return
    transient = (
        result.code is None
        or result.code < 400
        or result.code in {408, 429}
        or result.code >= 500
        or (result.code == 409 and result.message.startswith("concurrent_idempotent_requests:"))
    )
    row.retryable = transient
    if metrics is not None:
        if transient:
            metrics.failed_transient += 1
        else:
            metrics.failed_permanent += 1
    # A definitive rejection cannot have accepted THIS request. Preserve
    # uncertainty from any earlier request whose response was lost.
    if result.code is not None and 400 <= result.code < 500 and result.code != 408:
        row.uncertain_since = lease.prior_uncertainty
    attempt.message = result.message
    attempt.outcome = "transient" if transient else "permanent"
    row.status = (
        "failed" if not transient else "dead" if lease.number >= attempt_limit else "queued"
    )
    row.next_attempt_at = now + backoff(lease.number, result.retry_after, now)
    _receipt_status(session, row, "failed")


def _record_cloudflare_failure(
    session: Session,
    row: Outbox,
    lease: _Lease,
    attempt: models.EmailAttempt,
    result: ProviderResult,
    attempt_limit: int,
    now: datetime,
    metrics: DeliveryMetrics | None,
) -> None:
    code = result.code
    if metrics is not None:
        metrics.cloudflare_throttled += int(code == 429)
        metrics.cloudflare_auth_failures += int(code in {401, 403})
        metrics.cloudflare_uncertain += int(result.uncertain)
    attempt.message = result.message
    if not result.uncertain:
        row.uncertain_since = lease.prior_uncertainty
    if result.suppressed:
        attempt.outcome = "permanent"
        row.status = "suppressed"
        row.delivery_status = "suppressed"
        row.retryable = False
        _receipt_status(session, row, "suppressed")
        return
    retry_at = None
    if code == 429:
        # Cloudflare uses 429 for its unpublished daily limit too. Waiting it out
        # must not use up the message's own attempts.
        attempt_limit += 1
        row.effects = {
            **row.effects,
            "cloudflare_throttled_attempts": row.effects.get("cloudflare_throttled_attempts", 0)
            + 1,
        }
        retry_seconds = _retry_after_seconds(result.retry_after, now)
        if (
            retry_seconds is not None
            and 0 <= retry_seconds <= CLOUDFLARE_MAX_SHORT_THROTTLE_SECONDS
        ):
            retry_at = now + timedelta(seconds=retry_seconds)
        digest_pause_until = retry_at if retry_at is not None else _next_utc_day(now)
        if metrics is not None:
            metrics.cloudflare_digest_pause_until = max(
                metrics.cloudflare_digest_pause_until or now, digest_pause_until
            )
        if email_policy.provider_group(row.kind) == "digest":
            attempt.outcome = "transient"
            _defer_budget(session, row, now, metrics, retry_at=retry_at)
            return
    transient = (
        code is None
        or code < 400
        or code in {408, 429}
        or code >= 500
        or (code == 409 and result.vendor_code == 10206)
    )
    attempt.outcome = "unknown" if result.uncertain else "transient" if transient else "permanent"
    if metrics is not None:
        metrics.failed_transient += int(transient)
        metrics.failed_permanent += int(not transient)
    if lease.prior_uncertainty is not None and transient and not result.uncertain:
        # The recovery request was refused before acceptance. Keep waiting for
        # an event from the original attempt while allowing another safe try.
        row.effects = {**row.effects, "cloudflare_recovery_used": False}
    elif row.uncertain_since is not None:
        _settle_cloudflare_uncertainty(session, row, now)
        return
    # A rejected token or unready account says nothing about the message. Park it
    # where delivery_health requeue can recover it once the setup is fixed.
    setup_failure = code in {401, 403, 404}
    row.retryable = (transient or setup_failure) and row.kind != "delivery_test"
    row.status = (
        "failed"
        if not row.retryable
        else "dead" if setup_failure or lease.number >= attempt_limit else "queued"
    )
    row.next_attempt_at = (
        retry_at if retry_at is not None else now + backoff(lease.number, result.retry_after, now)
    )
    _receipt_status(session, row, "failed")


def attempt_delivery(
    session: Session,
    row_id: int,
    *,
    sender: Sender | None = None,
    now: datetime | None = None,
    metrics: DeliveryMetrics | None = None,
) -> bool:
    """One attempt, no sleeping. A committed lease counts even if the process dies."""
    from core.email_client import _configured_cloudflare_payload, send_email

    delivery_now = now
    settings = get_settings()
    address = session.scalar(
        select(models.EmailOutbox.recipient).where(models.EmailOutbox.id == row_id)
    )
    if address is None:
        session.commit()
        return False
    _address_lock(session, address)
    row = session.scalar(
        select(models.EmailOutbox)
        .where(models.EmailOutbox.id == row_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        session.commit()
        return False
    now = delivery_now or utcnow()
    settled = _settle_without_sending(session, row, address, now, metrics)
    if settled is not None:
        session.commit()
        return settled
    if row.user_id is not None and row.kind != "account_deleted":
        user = session.get(models.User, row.user_id)
        search_id = row.effects.get("saved_search_id")
        search = session.get(models.SavedSearch, search_id) if search_id else None
        if _recipient_withdrew(row, user, search):
            if row.kind == "closing_soon":
                _cancel_notice(session, row, now)
            else:
                row.status = "suppressed"
                _receipt_status(session, row, "suppressed")
            session.commit()
            return False
    _close_lost_attempt(session, row, now)
    provider = _provider_for(row, settings)
    if provider == "cloudflare" and row.uncertain_since is not None:
        if _settle_cloudflare_uncertainty(session, row, now):
            if metrics is not None:
                metrics.cloudflare_uncertain += 1
            session.commit()
            return False
    attempt_limit = (
        1
        if row.kind == "delivery_test"
        else settings.email_max_attempts
        + row.effects.get("recovery_attempts", 0)
        + row.effects.get("cloudflare_throttled_attempts", 0)
    )
    if _retire_if_exhausted(session, row, attempt_limit, now):
        session.commit()
        return False
    if (
        provider == "cloudflare"
        and _configured_cloudflare_payload(row.payload, settings, row.kind) is None
    ):
        row.status = "queued"
        row.lease_token = None
        row.lease_until = None
        row.last_error = CLOUDFLARE_CONFIGURATION_ERROR
        row.updated_at = now
        if metrics is not None:
            metrics.cloudflare_configuration_errors += 1
        else:
            logger.error(CLOUDFLARE_CONFIGURATION_ERROR)
        session.commit()
        return False
    # Serialize the cap across every worker AND API process. Recompute under
    # this lock; a per-step budget snapshot alone cannot enforce a global cap.
    session.execute(text("SELECT pg_advisory_xact_lock(702, 85)"))
    now = delivery_now or utcnow()
    if email_policy.is_expired(row, now):
        _expire_row(session, row, now, metrics)
        session.commit()
        return False
    if (
        provider == "cloudflare"
        and metrics is not None
        and metrics.cloudflare_digest_pause_until is not None
        and now < metrics.cloudflare_digest_pause_until
        and email_policy.provider_group(row.kind) == "digest"
    ):
        _defer_budget(session, row, now, metrics, retry_at=metrics.cloudflare_digest_pause_until)
        session.commit()
        return False
    if not _reserve_budget(session, row, settings, now, metrics):
        return False
    lease = _commit_lease(session, row, settings, now, provider)

    row = _relock_leased(session, row_id, address, lease, delivery_now or utcnow())
    if row is None:
        return False
    result = _call_provider(sender or send_email, lease, metrics)
    if delivery_now is None and lease.provider == "cloudflare" and result.code == 429:
        now = utcnow()
    _record_result(
        session, row, lease, result, attempt_limit=attempt_limit, now=now, metrics=metrics
    )
    session.commit()
    return result.provider_id is not None and not result.hard_bounced


def send(
    session: Session,
    sender: Sender,
    to: str,
    subject: str,
    html: str,
    body_text: str,
    *,
    kind: str,
    identity: object,
    user_id: uuid.UUID | None = None,
    headers: dict[str, str] | None = None,
    receipts: list[dict] | None = None,
    effects: dict | None = None,
    now: datetime | None = None,
    metrics: DeliveryMetrics | None = None,
) -> bool:
    from core.email_client import _format_from

    settings = get_settings()
    effects = dict(effects or {})
    preference = {
        "digest": "daily_digest",
        "instant_alert": "instant_alerts",
        "closing_soon": "closing_soon",
        "weekly_report": "weekly_report",
    }.get(kind)
    if kind == "saved_search_alert" and effects.get("saved_search_id"):
        preference = f"saved_search:{effects['saved_search_id']}"
    if preference:
        effects.setdefault("preference_key", preference)
    payload = {
        "from": _format_from(settings.resend_from_name, settings.resend_from_email),
        "to": [to],
        "subject": subject,
        "text": body_text,
        **({"html": html} if html else {}),
        **({"headers": headers} if headers else {}),
    }
    row = enqueue(
        session,
        to=to,
        kind=kind,
        identity=identity,
        payload=payload,
        user_id=user_id,
        receipts=receipts,
        effects=effects,
        now=now,
        metrics=metrics,
    )
    row_id = row.id
    session.commit()
    return attempt_delivery(session, row_id, sender=sender, now=now, metrics=metrics)


def drain(
    session: Session,
    *,
    now: datetime | None = None,
    limit: int = 200,
    sender: Sender | None = None,
    metrics: DeliveryMetrics | None = None,
    deadline: float | None = None,
) -> dict[str, int]:
    metrics = metrics if metrics is not None else DeliveryMetrics()
    delivery_now = now
    now = now or utcnow()
    retired = expire_queued(session, now=now)
    ids = list(
        session.scalars(
            select(Outbox.id)
            .where(
                or_(
                    (Outbox.status == "queued") & (Outbox.next_attempt_at <= now),
                    (Outbox.status == "sending") & (Outbox.lease_until <= now),
                )
            )
            .order_by(email_policy.priority_expression(), Outbox.created_at, Outbox.id)
            .limit(limit)
        )
    )
    # Release policy-update locks before taking any per-recipient send locks.
    session.commit()
    metrics.expired += retired["expired"]
    metrics.superseded += retired["superseded"]
    for row_id in ids:
        if deadline is not None and monotonic() >= deadline:
            break
        attempt_delivery(session, row_id, now=delivery_now, sender=sender, metrics=metrics)
    return metrics.counts()


def queue_health(session: Session, *, now: datetime | None = None) -> tuple[dict, int]:
    now = now or utcnow()
    priority = email_policy.priority_expression()
    health = {name: {"queued": 0, "oldest_due_hours": None} for name in email_policy.PRIORITY_NAMES}
    for index, count, oldest in session.execute(
        select(
            priority,
            func.count(),
            func.min(Outbox.created_at).filter(Outbox.next_attempt_at <= now),
        )
        .where(Outbox.status == "queued")
        .group_by(priority)
    ):
        health[email_policy.PRIORITY_NAMES[index]] = {
            "queued": count,
            "oldest_due_hours": round((now - oldest).total_seconds() / 3600, 2) if oldest else None,
        }
    terminal = session.scalar(
        select(func.count()).select_from(Outbox).where(Outbox.status.in_(TERMINAL_FAILURES))
    )
    return health, terminal


def classify(session: Session, *, now: datetime | None = None) -> dict[str, dict[str, int]]:
    now = now or utcnow()
    status = case(
        (Outbox.status.in_(TERMINAL_FAILURES), "terminal"),
        (Outbox.uncertain_since.is_not(None), "uncertain"),
        (email_policy.expirable() & email_policy.expired_expression(now), "would_expire"),
        (email_policy.expirable() & _newer_intent_exists(), "would_supersede"),
        (Outbox.next_attempt_at <= now, "eligible_now"),
    ).label("classification")
    classifications = (
        select(Outbox.kind, status)
        .where(Outbox.status.in_(("queued", *TERMINAL_FAILURES)) | (Outbox.status == "sending"))
        .subquery()
    )
    counts: dict[str, dict[str, int]] = {}
    for kind, category, count in session.execute(
        select(classifications.c.kind, classifications.c.classification, func.count())
        .where(classifications.c.classification.is_not(None))
        .group_by(classifications.c.kind, classifications.c.classification)
    ):
        counts.setdefault(kind, {})[category] = count
    return counts


def status_counts(session: Session) -> dict[str, int]:
    return dict(
        session.execute(
            select(models.EmailOutbox.status, func.count()).group_by(models.EmailOutbox.status)
        ).all()
    )


def requeue_dead(
    session: Session, *, apply: bool = False, now: datetime | None = None
) -> dict[str, int]:
    now = now or utcnow()
    counts = {"eligible": 0, "blocked": 0}
    query = select(models.EmailOutbox).where(models.EmailOutbox.status == "dead")
    if apply:
        query = query.with_for_update(skip_locked=True).execution_options(populate_existing=True)
    for row in session.scalars(query):
        if not row.retryable or not retry_is_safe(row, now):
            counts["blocked"] += 1
            continue
        counts["eligible"] += 1
        if apply:
            row.status = "queued"
            row.next_attempt_at = now
            row.updated_at = now
            # Recovery grants another bounded set of attempts; attempt numbers
            # remain monotonic so history and daily budget can never be erased.
            row.effects = {
                **row.effects,
                "recovery_attempts": row.attempts
                - row.effects.get("cloudflare_throttled_attempts", 0),
            }
    return counts
