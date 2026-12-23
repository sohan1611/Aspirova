"""Pull Cloudflare delivery events and acknowledge committed receipts."""

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.config import get_settings
from core.email_client import CLOUDFLARE_API
from core.email_events import (
    RECONCILIATION_WINDOW,
    EmailEvent,
    apply_cloudflare_event,
    normalize_message_id,
)

EVENT_PREFIX = "cf.email.sending.message."
EVENT_TYPES = {"delivered", "deferred", "bounced", "failed", "rejected", "complained"}


@dataclass
class PullCounts:
    pulled: int = 0
    matched: int = 0
    unmatched: int = 0
    replayed: int = 0
    malformed: int = 0
    errors: int = 0


def _required_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("Invalid email event field")
    return value


def _decode(message: dict) -> EmailEvent:
    body = message.get("body")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            metadata = message.get("metadata") or {}
            content_type = metadata.get("CF-Content-Type") if isinstance(metadata, dict) else None
            if content_type not in ("json", "bytes", "base64"):
                raise ValueError("Invalid email event encoding") from None
            body = json.loads(base64.b64decode(body, validate=True))
    if not isinstance(body, dict):
        raise ValueError("Invalid email event body")
    event_type = _required_text(body.get("type"))
    event = event_type.removeprefix(EVENT_PREFIX)
    data, metadata = body.get("payload"), body.get("metadata")
    if (
        not event_type.startswith(EVENT_PREFIX)
        or event not in EVENT_TYPES
        or not isinstance(data, dict)
        or not isinstance(metadata, dict)
    ):
        raise ValueError("Invalid email event envelope")
    occurred_at = datetime.fromisoformat(_required_text(metadata.get("eventTimestamp")))
    if occurred_at.tzinfo is None:
        raise ValueError("Missing email event time zone")
    occurred_at = occurred_at.astimezone(UTC)
    if occurred_at < datetime.min.replace(tzinfo=UTC) + RECONCILIATION_WINDOW:
        raise ValueError("Email event time is out of range")
    message_id = _required_text(normalize_message_id(_required_text(data.get("messageId"))))
    subject = data.get("subject")
    if subject is not None and (not isinstance(subject, str) or "\0" in subject):
        raise ValueError("Invalid email event subject")
    rejection = data.get("rejection")
    if event == "rejected":
        event = (
            "suppressed"
            if isinstance(rejection, dict) and rejection.get("reason") == "suppressed"
            else "failed"
        )
    bounce = data.get("bounce")
    return EmailEvent(
        event_id=_required_text(data.get("eventId")),
        provider_id=message_id,
        status=event,
        recipients=[_required_text(data.get("recipient"))],
        subject=subject,
        occurred_at=occurred_at,
        hard_bounce=event == "bounced"
        and isinstance(bounce, dict)
        and bounce.get("type") == "hard",
    )


def _queue_request(url: str, headers: dict, body: dict, deadline: float) -> dict:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Email queue time limit reached")
    response = httpx.post(url, headers=headers, json=body, timeout=min(4.0, remaining / 4))
    data = response.json()
    if not response.is_success or not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError("Email queue request failed")
    return data


def pull_events(session: Session) -> PullCounts:
    settings = get_settings()
    counts = PullCounts()
    if not settings.cloudflare_email_queue_id.strip():
        return counts
    if not (
        settings.cloudflare_email_account_id.strip() and settings.cloudflare_email_api_token.strip()
    ):
        counts.errors += 1
        return counts
    url = (
        f"{CLOUDFLARE_API}/{settings.cloudflare_email_account_id}"
        f"/queues/{settings.cloudflare_email_queue_id}/messages"
    )
    headers = {"Authorization": f"Bearer {settings.cloudflare_email_api_token}"}
    deadline = monotonic() + 30
    try:
        for _ in range(20):
            if monotonic() >= deadline:
                break
            data = _queue_request(
                f"{url}/pull", headers, {"batch_size": 25, "visibility_timeout_ms": 60000}, deadline
            )
            result = data.get("result")
            messages = result.get("messages") if isinstance(result, dict) else None
            if not isinstance(messages, list):
                raise ValueError("Invalid email queue response")
            if not messages:
                break
            counts.pulled += len(messages)
            acks, retries = [], []
            for message in messages:
                if monotonic() >= deadline - 1:
                    break
                lease = message.get("lease_id") if isinstance(message, dict) else None
                if not isinstance(lease, str) or not lease:
                    counts.malformed += 1
                    continue
                try:
                    receipt = _decode(message)
                except (ValueError, OverflowError, binascii.Error, RecursionError):
                    counts.malformed += 1
                else:
                    try:
                        # A send may hold the recipient lock. Release the event for
                        # retry rather than letting it use up the worker's polling time.
                        session.execute(select(func.set_config("lock_timeout", "400ms", True)))
                        session.execute(select(func.set_config("statement_timeout", "400ms", True)))
                        outcome = apply_cloudflare_event(session, receipt)
                        session.commit()
                    except Exception:
                        session.rollback()
                        counts.errors += 1
                        retries.append({"lease_id": lease})
                        continue
                    setattr(counts, outcome, getattr(counts, outcome) + 1)
                acks.append({"lease_id": lease})
            if acks or retries:
                _queue_request(f"{url}/ack", headers, {"acks": acks, "retries": retries}, deadline)
            if retries:
                # A persistent database failure must not instantly exhaust queue retries.
                break
    except (httpx.HTTPError, OSError, ValueError):
        counts.errors += 1
    return counts
