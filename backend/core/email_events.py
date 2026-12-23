"""Apply trusted provider receipts. Authentication lives at the transport boundaries."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core import models
from core.email_outbox import _accepted, _address_lock, _receipt_status, suppress_address, utcnow

DELIVERY_PRIORITY = {
    "sent": 0,
    "deferred": 0,
    "delivered": 1,
    "failed": 2,
    "suppressed": 2,
    "bounced": 3,
    "complained": 4,
}
CLOUDFLARE_EVENT_PREFIX = "cloudflare/"
RECONCILIATION_WINDOW = timedelta(hours=24)
Outbox = models.EmailOutbox
Attempt = models.EmailAttempt


@dataclass(frozen=True)
class EmailEvent:
    event_id: str
    provider_id: str
    status: str
    recipients: list[str]
    hard_bounce: bool = False
    outbox_key: str | None = None
    subject: str | None = None
    occurred_at: datetime | None = None


def normalize_message_id(message_id: str) -> str:
    return message_id.strip("<> \t\r\n")


def apply_event(
    session: Session, event_id: str, payload: dict, *, now: datetime | None = None
) -> bool:
    now = now or utcnow()
    event = payload.get("type", "").removeprefix("email.")
    if event not in DELIVERY_PRIORITY or event == "deferred":
        return False
    data = payload.get("data", {})
    provider_id = data.get("email_id")
    if not isinstance(provider_id, str) or not provider_id:
        raise ValueError("Missing provider message id")
    recipients = data.get("to", [])
    if not isinstance(recipients, list) or any(not isinstance(a, str) for a in recipients):
        raise ValueError("Invalid recipient list")
    tags = data.get("tags") or {}
    if isinstance(tags, list):
        tags = {t.get("name"): t.get("value") for t in tags if isinstance(t, dict)}
    tag_key = tags.get("outbox_key") if isinstance(tags, dict) else None
    bounce = data.get("bounce") or {}
    receipt = EmailEvent(
        event_id,
        provider_id,
        event,
        recipients,
        hard_bounce=event == "bounced"
        and (
            not isinstance(bounce, dict)
            or str(bounce.get("type", "Permanent")).lower() in {"permanent", "hard"}
        ),
        outbox_key=tag_key if isinstance(tag_key, str) else None,
    )
    return _apply(session, receipt, now, cloudflare=False) != "replayed"


def apply_cloudflare_event(
    session: Session, receipt: EmailEvent, *, now: datetime | None = None
) -> Literal["matched", "unmatched", "replayed"]:
    return _apply(session, receipt, now or utcnow(), cloudflare=True)


def _resend_row(session: Session, receipt: EmailEvent) -> Outbox | None:
    query = select(Outbox).where(
        func.coalesce(Outbox.effects["email_provider"].astext, "resend") == "resend"
    )
    row = session.scalar(query.where(Outbox.provider_id == receipt.provider_id))
    if row is None and receipt.outbox_key is not None:
        row = session.scalar(query.where(Outbox.dedupe_key == "email/" + receipt.outbox_key))
    return row


def _cloudflare_row(session: Session, receipt: EmailEvent, address: str) -> Outbox | None:
    message_id = normalize_message_id(receipt.provider_id)
    query = select(Outbox).where(
        Outbox.effects["email_provider"].astext == "cloudflare",
        Outbox.recipient == address,
    )
    accepted = query.where(Outbox.provider_id.is_not(None))
    # Fast path through the unique provider_id index, then compare normalized IDs.
    whole_id = func.btrim(Outbox.provider_id, "<> \t\r\n")
    for criterion in (
        Outbox.provider_id.in_((receipt.provider_id, message_id, f"<{message_id}>")),
        whole_id == message_id,
        func.split_part(whole_id, "@", 1) == message_id.partition("@")[0],
    ):
        candidates = session.scalars(accepted.where(criterion).limit(2)).all()
        if candidates:
            return candidates[0] if len(candidates) == 1 else None
    if receipt.subject is None or receipt.occurred_at is None:
        return None
    # Count attempts, including two attempts on the same intent. A later
    # submission also rules out fallback, since the event predates it.
    candidates = session.execute(
        select(Outbox, Attempt.started_at)
        .join(Attempt, Attempt.outbox_id == Outbox.id)
        .where(
            Outbox.recipient == address,
            Outbox.payload["subject"].astext == receipt.subject,
            Outbox.effects["attempt_providers"][cast(Attempt.number, String)].astext
            == "cloudflare",
            Attempt.started_at >= receipt.occurred_at - RECONCILIATION_WINDOW,
            or_(
                Attempt.outcome.in_(("sending", "unknown")),
                Attempt.started_at > receipt.occurred_at,
            ),
        )
        .limit(2)
    ).all()
    if len(candidates) != 1:
        return None
    row, started_at = candidates[0]
    if started_at <= receipt.occurred_at and row.provider_id is None and row.uncertain_since:
        return row
    return None


def _apply(
    session: Session, receipt: EmailEvent, now: datetime, *, cloudflare: bool
) -> Literal["matched", "unmatched", "replayed"]:
    event = receipt.status
    provider_id = receipt.provider_id
    addresses = {address.strip().lower() for address in receipt.recipients}
    row = None if cloudflare else _resend_row(session, receipt)
    if row:
        addresses.add(row.recipient)
    for address in sorted(addresses):
        _address_lock(session, address)
    if cloudflare:
        row = _cloudflare_row(session, receipt, next(iter(addresses)))
    inserted = session.scalar(
        insert(models.EmailWebhookEvent)
        .values(
            event_id=CLOUDFLARE_EVENT_PREFIX + receipt.event_id if cloudflare else receipt.event_id,
            provider_id=provider_id,
            event_type=event,
            created_at=receipt.occurred_at or now,
        )
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(models.EmailWebhookEvent.event_id)
    )
    if inserted is None:
        return "replayed"
    if row is not None:
        row = session.scalar(
            select(models.EmailOutbox)
            .where(models.EmailOutbox.id == row.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if cloudflare and event == "suppressed" and row.sent_at is None:
            # A provider-side suppression can resolve an unknown send without acceptance.
            row.provider_id = row.provider_id or provider_id
            row.lease_until = None
            row.lease_token = None
            row.updated_at = now
            _receipt_status(session, row, "suppressed")
        else:
            _accepted(
                session, row, row.provider_id or provider_id if cloudflare else provider_id, now
            )
        if cloudflare:
            row.uncertain_since = None
            if event == "deferred":
                row.effects = {**row.effects, "cloudflare_deferred": True}
        previous = row.delivery_status or "sent"
        if DELIVERY_PRIORITY[event] >= DELIVERY_PRIORITY[previous]:
            row.delivery_status = event
            if event in {"failed", "suppressed", "bounced", "complained"}:
                row.last_error = f"Provider reported email {event}"
        if row.delivery_status in {"failed", "suppressed", "bounced", "complained"}:
            # Acceptance is permanent (ledger remains sent), delivery failed.
            # Never submit an already accepted email again; surface it to operators.
            row.status = "failed"
            row.retryable = False
    if event == "complained" or receipt.hard_bounce or (event == "suppressed" and not cloudflare):
        for address in sorted(addresses):
            suppress_address(session, address, event, now)
    return "matched" if row is not None else "unmatched"
