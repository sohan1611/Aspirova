"""Authenticated in-app notification center endpoints."""

import base64
import json
import logging
import uuid
from datetime import datetime, timezone
from html import escape
from typing import Literal
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import DateTime, func, literal, or_, select, tuple_, update
from sqlalchemy.orm import Session

from api.auth import get_current_user
from api.deps import get_db
from api.schemas import MarkNotificationsReadRequest, NotificationItem, NotificationsResponse
from core import digest_consent, models
from core.career_calendar import REMINDER_PREFERENCE
from core.unsubscribe import verify_token
from pipeline.career_reminders import REMINDER_TYPE, reminder_copy
from pipeline.programme_watch_notifications import programme_watch_copy

router = APIRouter()
logger = logging.getLogger(__name__)


def _notification_copy(
    notification_type: str,
    opportunity_title: str | None,
    company_name: str | None,
    meta: dict | None = None,
) -> tuple[str, str]:
    """Return client-ready copy so notification rendering stays server-side."""
    if notification_type == REMINDER_TYPE:
        return reminder_copy(meta or {})
    if notification_type == "report_resolved":
        values = meta or {}
        return (
            "Your report was resolved",
            f"{values.get('reference', '')}: {values.get('note', '')}",
        )
    if notification_type == "saved_closed":
        title = opportunity_title or "An opportunity"
        company = company_name or "Unknown company"
        return "A saved listing closed", f"‘{title}’ at {company} stopped accepting applications."
    if notification_type == "saved_safety":
        title = opportunity_title or "An opportunity"
        flag = (meta or {}).get("safety") or {}
        label = "reported as a scam" if flag.get("kind") == "scam" else "withdrawn"
        return "Safety warning", f"‘{title}’ was {label}. Don't pay fees or share documents."
    if notification_type == "closing_soon":
        title = opportunity_title or "An opportunity"
        return "Closing soon", f"‘{title}’ closes soon — don’t miss it."
    if notification_type == "instant_alert":
        title = opportunity_title or "An opportunity"
        company = company_name or "a company you follow"
        return "New at a company you follow", f"We found ‘{title}’ at {company}."
    # `digest` is the legacy type currently emitted by the notification
    # worker. Keep it readable alongside the specified `daily_digest` type.
    if notification_type in {"daily_digest", "digest"}:
        return "Your daily digest", "New opportunities matched your interests today."
    if notification_type == "weekly_report":
        return "Your weekly career report", "Your week in opportunities is ready."
    return notification_type.replace("_", " ").title(), ""


def _delivered_notification_filter():
    # Accounting-only row for notice-only mail; the existing saved_* in-app
    # notices already represent its content, so never add a duplicate card.
    return (models.Notification.type != "saved_listing_notice") & or_(
        models.Notification.status == "sent", models.Notification.sent_at.is_not(None)
    )


def _encode_cursor(created_at: datetime, notification_id: int) -> str:
    payload = json.dumps([created_at.isoformat(), notification_id], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        raw_timestamp, notification_id = json.loads(
            base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        created_at = datetime.fromisoformat(raw_timestamp)
        if created_at.tzinfo is None or type(notification_id) is not int:
            raise ValueError
        if not 0 < notification_id < 2**63:
            raise ValueError
        return created_at, notification_id
    except (TypeError, ValueError, RecursionError):
        raise HTTPException(status_code=422, detail="Invalid notification cursor") from None


@router.get("/notifications", response_model=NotificationsResponse)
def list_notifications(
    limit: int = Query(30, ge=1, le=100),
    before: str | None = Query(None, max_length=128),
    unread_only: bool = False,
    category: str | None = Query(None, max_length=100),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> NotificationsResponse:
    cursor = _decode_cursor(before) if before is not None else None
    # Legacy sent rows can lack sent_at. A fixed fallback keeps their position
    # stable across requests, with the primary key breaking timestamp ties.
    created_at = func.coalesce(
        models.Notification.sent_at,
        literal(datetime(1970, 1, 1, tzinfo=timezone.utc), type_=DateTime(timezone=True)),
    )
    query = (
        select(
            models.Notification,
            models.Opportunity,
            models.Company,
            created_at.label("notification_created_at"),
        )
        .select_from(models.Notification)
        .outerjoin(
            models.Opportunity,
            models.Notification.opportunity_id == models.Opportunity.id,
        )
        .outerjoin(models.Company, models.Opportunity.company_id == models.Company.id)
        .where(models.Notification.user_id == user.id, _delivered_notification_filter())
    )
    if unread_only:
        query = query.where(models.Notification.read_at.is_(None))
    if category is not None:
        query = query.where(models.Notification.type == category)
    if cursor is not None:
        query = query.where(tuple_(created_at, models.Notification.id) < tuple_(*cursor))
    rows = db.execute(
        query.order_by(created_at.desc(), models.Notification.id.desc()).limit(limit + 1)
    ).all()

    items = []
    for notification, opportunity, company, notification_created_at in rows[:limit]:
        opportunity_title = opportunity.title if opportunity else None
        company_name = company.name if company else None
        meta = notification.meta if isinstance(notification.meta, dict) else {}
        title, body = _notification_copy(notification.type, opportunity_title, company_name, meta)
        if notification.type == "programme_watch":
            title, body = programme_watch_copy(meta)
        items.append(
            NotificationItem(
                id=notification.id,
                type=notification.type,
                title=title,
                body=body,
                opportunity_slug=opportunity.slug if opportunity else None,
                programme_slug=(
                    meta.get("programme_slug")
                    if notification.type in {"programme_watch", REMINDER_TYPE}
                    else None
                ),
                opportunity_title=opportunity_title,
                company_name=company_name,
                created_at=notification_created_at,
                read=notification.read_at is not None,
            )
        )

    next_cursor = _encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return NotificationsResponse(
        items=items, unread=_unread_count(db, user.id), next_cursor=next_cursor
    )


def _unread_count(db: Session, user_id: uuid.UUID) -> int:
    unread = db.scalar(
        select(func.count(models.Notification.id)).where(
            models.Notification.user_id == user_id,
            _delivered_notification_filter(),
            models.Notification.read_at.is_(None),
        )
    )
    return unread or 0


@router.get("/notifications/unread-count", response_model=dict[str, int])
def get_unread_count(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict[str, int]:
    return {"unread": _unread_count(db, user.id)}


@router.post("/notifications/read", response_model=dict[str, int])
def mark_notifications_read(
    body: MarkNotificationsReadRequest | None = None,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict[str, int]:
    statement = (
        update(models.Notification)
        .where(
            models.Notification.user_id == user.id,
            models.Notification.read_at.is_(None),
        )
        .values(read_at=func.now())
    )
    if body is not None and body.ids is not None:
        statement = statement.where(models.Notification.id.in_(body.ids))
    result = db.execute(statement)
    unread = _unread_count(db, user.id)
    db.commit()
    return {"unread": unread, "changed": result.rowcount}


_UNSUB_DONE = "You've been unsubscribed."
_UNSUB_INVALID = "This unsubscribe link didn't work."
_UNSUB_INVALID_DETAIL = (
    "It may be from an older email. You can turn off any Aspirova email from your account settings."
)
_UNSUB_CONFIRM = "Stop receiving these emails?"
_UNSUB_CONFIRM_DETAIL = "You can re-enable this any time in your Aspirova account settings."
_EMAIL_SETTINGS_URL = "https://www.aspirova.org/account?section=notifications"
_UnsubscribeOutcome = Literal["unsubscribed", "invalid", "no_user"]


def _unsub_page(
    heading: str,
    detail: str,
    confirm_token: str | None = None,
    show_settings_link: bool = False,
    confirm_path: str = "/notifications/unsubscribe",
    confirm_label: str = "Yes, unsubscribe",
) -> Response:
    """Minimal self-contained HTML. No external assets - this is read by people
    who have just left, on unknown clients, and must render everywhere."""
    button = ""
    if confirm_token is not None:
        # Token stays in the query string, not a form field: Gmail's one-click
        # POST puts it there, so the endpoint reads it from there, and this form
        # must post the same shape.
        action = escape(f"{confirm_path}?token={quote_plus(confirm_token)}", quote=True)
        button = (
            f'<form method="post" action="{action}" style="margin:22px 0 0">'
            '<button type="submit" style="background:#5e2b47;border:0;border-radius:8px;'
            "color:#fff;cursor:pointer;font-family:Arial,Helvetica,sans-serif;font-size:15px;"
            f'font-weight:700;padding:12px 22px">{escape(confirm_label)}</button>'
            "</form>"
        )
    settings_link = ""
    if show_settings_link:
        settings_link = (
            f'<p style="font-family:Arial,Helvetica,sans-serif;font-size:14px;margin:18px 0 0">'
            f'<a href="{_EMAIL_SETTINGS_URL}" style="color:#5e2b47">'
            "Open email settings</a></p>"
        )
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Aspirova</title></head>"
        '<body style="background:#faf7f0;margin:0;padding:48px 16px">'
        '<div style="background:#fff;border:1px solid #e7e0d4;border-radius:12px;'
        'margin:0 auto;max-width:520px;padding:32px 28px">'
        "<p style=\"color:#5e2b47;font-family:Georgia,'Times New Roman',serif;font-size:22px;"
        'font-weight:700;margin:0 0 18px">Aspirova</p>'
        "<p style=\"color:#2b2620;font-family:Georgia,'Times New Roman',serif;font-size:20px;"
        f'line-height:28px;margin:0 0 10px">{escape(heading, quote=False)}</p>'
        '<p style="color:#6b6259;font-family:Arial,Helvetica,sans-serif;font-size:14px;'
        f'line-height:21px;margin:0">{escape(detail, quote=False)}</p>'
        f"{button}"
        f"{settings_link}"
        "</div></body></html>"
    )


def _apply_unsubscribe(token: str, db: Session) -> _UnsubscribeOutcome:
    """Turn off the preferences the token names and report the outcome."""
    verified = verify_token(token)
    if verified is None:
        return "invalid"

    user_id, preference_key = verified
    if preference_key == digest_consent.KEEP_TOKEN_KEY:
        return "invalid"
    saved_search_id = None
    if preference_key.startswith("saved_search:"):
        try:
            saved_search_id = int(preference_key.partition(":")[2])
        except ValueError:
            return "invalid"
        # Generated IDs are positive Postgres bigint values. Reject overflow before SQL.
        if not 0 < saved_search_id < 2**63:
            return "invalid"

    try:
        user = db.get(
            models.User,
            uuid.UUID(user_id),
            populate_existing=True,
            with_for_update={"key_share": True},
        )
    except (ValueError, AttributeError, TypeError):
        return "invalid"
    if user is None or user.deleted_at is not None:
        return "no_user"

    if saved_search_id is not None:
        saved_search = db.scalar(
            select(models.SavedSearch).where(
                models.SavedSearch.id == saved_search_id,
                models.SavedSearch.user_id == user.id,
            )
        )
        if saved_search is not None:
            saved_search.alerts_enabled = False
            db.commit()
        return "unsubscribed"

    keys = (
        ("closing_soon", REMINDER_PREFERENCE)
        if preference_key == f"closing_soon+{REMINDER_PREFERENCE}"
        else (preference_key,)
    )
    turned_off = dict.fromkeys(keys, False)
    user.notification_prefs = {**(user.notification_prefs or {}), **turned_off}
    db.commit()
    return "unsubscribed"


def _unsubscribe_detail(preference_key: str) -> str:
    if preference_key.startswith("saved_search:"):
        return (
            "You won't get alerts for this saved search any more. "
            "You can turn them back on under Saved searches in your account."
        )
    if preference_key == "closing_soon+career_reminders":
        return (
            "You won't get updates about your saved opportunities or career calendar reminders "
            "by email any more. In-app warnings stay on. "
            "You can turn them back on in your account settings."
        )
    if preference_key == "closing_soon":
        return (
            "You won't get updates about your saved opportunities (deadline reminders, "
            "closures and safety warnings) by email any more. In-app warnings stay on. "
            "You can turn them back on in your account settings."
        )
    list_name = {
        "daily_digest": "the daily digest (opportunities, hackathons and watched programmes)",
        "hackathon_digest": "the hackathon digest",
        "instant_alerts": "company alerts",
        "career_reminders": "career calendar reminders",
        "weekly_report": "the weekly career report",
    }.get(preference_key, "these emails")
    return f"You won't get {list_name} any more. You can turn it back on in your account settings."


@router.post("/notifications/unsubscribe")
def unsubscribe_post(token: str = Query(...), db: Session = Depends(get_db)) -> Response:
    """One-click unsubscribe. Deliberately unauthenticated.

    Gmail POSTs here itself, on the reader's behalf, with no session and no
    chance to confirm - that is what List-Unsubscribe-Post means. The token is
    the authorisation: it is signed, names exactly one user and one preference,
    and can do nothing else.

    Always answers 200 because Gmail treats a non-2xx as a broken unsubscribe.
    An honest invalid-signature page reveals nothing about whether a user exists;
    a valid token for a missing user is still treated as success.
    """
    outcome = _apply_unsubscribe(token, db)
    if outcome == "invalid":
        # Do not log the token or a user id: URLs leak through logs easily, and
        # the warning only needs to identify that verification failed.
        logger.warning("unsubscribe rejected: invalid token signature or format")
        return _unsub_page(
            _UNSUB_INVALID,
            _UNSUB_INVALID_DETAIL,
            show_settings_link=True,
        )

    # Both outcomes mean there is nothing left to unsubscribe. Re-verification
    # is only for list-specific copy; the database mutation happened exactly
    # once inside _apply_unsubscribe.
    verified = verify_token(token)
    preference_key = verified[1] if verified is not None else ""
    return _unsub_page(_UNSUB_DONE, _unsubscribe_detail(preference_key))


@router.get("/notifications/unsubscribe")
def unsubscribe_get(token: str = Query(...), db: Session = Depends(get_db)) -> Response:
    """GET only ASKS. It must never change anything.

    This is the difference between the header and the visible footer link.
    List-Unsubscribe is fetched by machines: Gmail POSTs it, but security
    scanners, link previewers and corporate mail gateways issue GETs on every
    URL they find in a message - including this one, without a human involved.
    While GET unsubscribed, any such prefetch silently opted a reader out of
    mail they never asked to stop.

    So GET renders a confirmation with a button that POSTs. RFC 8058 one-click
    is unaffected because it is defined as a POST, and a human who pastes the
    link still gets somewhere sensible.
    """
    return _unsub_page(_UNSUB_CONFIRM, _UNSUB_CONFIRM_DETAIL, confirm_token=token)


_KEEP_INVALID = "This link didn't work."
_KEEP_INVALID_DETAIL = (
    "It may be from an older email. You can turn on the digest from your account settings."
)


def _keep_digest_user_id(token: str) -> uuid.UUID | None:
    verified = verify_token(token)
    if verified is None or verified[1] != digest_consent.KEEP_TOKEN_KEY:
        return None
    try:
        return uuid.UUID(verified[0])
    except ValueError:
        return None


def _keep_digest_invalid() -> Response:
    # Never log the token: URLs leak through logs easily.
    logger.warning("keep digest rejected: invalid token or account")
    return _unsub_page(_KEEP_INVALID, _KEEP_INVALID_DETAIL, show_settings_link=True)


@router.get("/notifications/keep-digest")
def keep_digest_get(token: str = Query(...)) -> Response:
    """The digest's "Keep sending me this" link. GET only asks, like unsubscribe_get.

    Mail scanners open every link in a message, so a GET cannot count as a yes.
    """
    if _keep_digest_user_id(token) is None:
        return _keep_digest_invalid()
    return _unsub_page(
        "Keep getting the opportunity digest?",
        "We'll keep emailing you new opportunities. You can stop at any time.",
        confirm_token=token,
        confirm_path=digest_consent.KEEP_PATH,
        confirm_label="Yes, keep sending it",
    )


@router.post("/notifications/keep-digest")
def keep_digest_post(token: str = Query(...), db: Session = Depends(get_db)) -> Response:
    """Record a yes. Unauthenticated: the signed token names one reader and one answer."""
    user_id = _keep_digest_user_id(token)
    # Lock the row so a concurrent change to another preference is not overwritten.
    user = user_id and db.get(
        models.User, user_id, populate_existing=True, with_for_update={"key_share": True}
    )
    if not user or user.deleted_at is not None:
        return _keep_digest_invalid()
    user.notification_prefs = {
        **(user.notification_prefs or {}),
        digest_consent.PREFERENCE: True,
    }
    db.commit()
    return _unsub_page(
        "Thanks, we'll keep sending it.",
        "The opportunity digest will keep coming. You can stop it at any time from "
        "any digest, or from your account settings.",
        show_settings_link=True,
    )
