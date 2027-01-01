"""Razorpay checkout + webhook (Doc 02 sec 3.9, Doc handoffs/
PHASE-2-HANDOFF.md sec 2/6). Test-mode keys first - "never auto-charge or
auto-create live billing" (Doc handoffs/PHASE-2-HANDOFF.md sec 2); going
live is the user's own action in the Razorpay dashboard, not something
this code decides.

Subscription state is driven entirely by Razorpay's webhook events, never
guessed client-side or optimistically set on checkout - the webhook is the
single source of truth for `subscriptions.status`, matching how Razorpay
itself models the lifecycle (checkout success is not the same event as a
subscription actually being confirmed active).

total_count (Razorpay's "number of billing cycles before the subscription
naturally ends") is set high enough to behave as "recurring until
cancelled" in practice, since Razorpay Subscriptions have no literal
"forever" option: 120 for monthly (10 years), 10 for annual (10 years).
This is a judgment call flagged for architect review, not a documented
canon value.
"""

import logging
from datetime import datetime, timedelta, timezone
from html import escape
from typing import NoReturn

import razorpay
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from api.auth import get_current_user
from api.deps import get_db
from core import email_outbox, models
from core.config import get_settings
from core.email_client import send_email
from core.email_templates import subscription_layout, text_footer
from core.gating import (
    active_subscription_filters,
    active_subscription_order,
    paid_subscription,
)
from core.mail_recipients import lock_recipient
from core.plans import RETIRED_PLAN_KEYS
from core.ratelimit import check_rate_limit
from core.razorpay_client import RazorpayNoAnswer, make_razorpay_client
from core.redis_client import get_redis

router = APIRouter()

logger = logging.getLogger(__name__)

CHECKOUT_PER_MINUTE = 5
_TOTAL_COUNT_BY_BILLING = {"monthly": 120, "annual": 10}
PLAN_CHANGE_POLICY_DETAIL = (
    "Plan changes aren't supported while a subscription is active - Razorpay "
    "can't modify an active subscription. Cancel your current plan (you keep "
    "access until it ends), then subscribe to the plan you want."
)
PROVIDER_NOT_CONFIRMED_DETAIL = (
    "We couldn't confirm this with the payment provider. Please try again."
)

# Razorpay subscription-lifecycle events this handler acts on -> our
# subscriptions.status. Events not listed here (e.g. subscription.
# authenticated, .paused, .resumed) currently have no product behavior
# tied to them and are acknowledged but ignored, not silently 500'd.
_STATUS_BY_EVENT = {
    "subscription.activated": "active",
    "subscription.charged": "active",
    "subscription.completed": "canceled",
    "subscription.cancelled": "canceled",
    "subscription.halted": "past_due",
}
_TERMINAL_STATUSES = frozenset({"canceled"})


def _webhook_event_time(created_at: object) -> datetime | None:
    """Razorpay's event creation time (top-level created_at, Unix seconds),
    or None when it is missing or invalid."""
    if isinstance(created_at, bool) or not isinstance(created_at, int) or created_at <= 0:
        return None
    try:
        return datetime.fromtimestamp(created_at, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _send_subscription_status_email(
    db: Session, subscription: models.Subscription, new_status: str
) -> None:
    """Best-effort customer email plus delivery record after a status transition."""

    try:
        user = lock_recipient(db, subscription.user_id, skip_locked=False)
        if user is None or not user.email:
            return

        plan = db.scalar(select(models.Plan).where(models.Plan.id == subscription.plan_id))
        if plan is None:
            return

        plan_name = escape(plan.key.replace("_", " ").title(), quote=True)
        site_url = get_settings().site_url.rstrip("/")

        if new_status == "active":
            subject = "Your Aspirova Pro is active"
            html = subscription_layout(
                plan_name=plan.key.replace("_", " ").title(),
                active=True,
                display_name=user.display_name,
            )
            text = (
                f"Your {plan_name} plan is now active.\n\n"
                "Your Pro features are ready whenever you are.\n"
                f"Open Aspirova: {site_url}\n\n"
                f"{text_footer(variant='transactional')}"
            )
            notification_type = "subscription_activated"
        else:
            subject = "We couldn't process your payment"
            html = subscription_layout(
                plan_name=plan.key.replace("_", " ").title(),
                active=False,
                display_name=user.display_name,
            )
            text = (
                f"We couldn't process the payment for your {plan_name} plan.\n\n"
                "Please update your payment method. Pro features are paused until your payment "
                "succeeds.\n"
                f"View your subscription: {site_url}/account?section=subscription\n\n"
                f"{text_footer(variant='transactional')}"
            )
            notification_type = "subscription_payment_failed"

        email_outbox.send(
            db,
            send_email,
            user.email,
            subject,
            html,
            text,
            user_id=user.id,
            kind=notification_type,
            identity=[subscription.id, new_status, subscription.last_webhook_event_at],
            receipts=[
                {
                    "meta": {
                        "subscription_id": subscription.id,
                        "razorpay_sub_id": subscription.razorpay_sub_id,
                    }
                }
            ],
        )
    except Exception:
        # The subscription state was committed before this helper is called.
        db.rollback()
        logger.exception(
            "subscription email notification failed for subscription %s", subscription.id
        )


def _razorpay_client() -> razorpay.Client:
    settings = get_settings()
    if not (settings.razorpay_key_id and settings.razorpay_key_secret):
        raise HTTPException(status_code=503, detail="Payments are not configured yet")
    return make_razorpay_client(settings.razorpay_key_id, settings.razorpay_key_secret)


class UpgradeVerificationRequest(BaseModel):
    razorpay_order_id: str = Field(max_length=256)
    razorpay_payment_id: str = Field(max_length=256)
    # Razorpay's checker raises a TypeError, not "invalid", on other characters.
    razorpay_signature: str = Field(max_length=512, pattern=r"^[!-~]+$")


class AnnualSwitchVerificationRequest(UpgradeVerificationRequest):
    pass


def _send_upgrade_reconciliation_alert(
    db: Session,
    subscription: models.Subscription,
    target_plan: models.Plan,
    upgrade: models.SubscriptionUpgrade,
    old_razorpay_sub_id: str | None = None,
) -> None:
    """Best-effort founder alert for a paid plan change needing Razorpay repair."""

    try:
        settings = get_settings()
        if not settings.waitlist_notify_email:
            return

        from_plan = db.get(models.Plan, upgrade.from_plan_id)
        from_plan_key = from_plan.key if from_plan is not None else "unknown"
        amount_rupees = upgrade.amount_paise / 100
        razorpay_sub_id = (
            old_razorpay_sub_id if old_razorpay_sub_id is not None else subscription.razorpay_sub_id
        )
        if upgrade.kind == "monthly_to_annual_switch":
            alert_title = "A paid annual switch needs manual Razorpay cancellation."
            subject = "Aspirova annual switch needs manual Razorpay cancellation"
            reconciliation_sentence = (
                "The customer paid for annual and has annual access, but their OLD MONTHLY "
                f"subscription {razorpay_sub_id} is still active in Razorpay and must be "
                "CANCELLED MANUALLY in the dashboard to stop double-billing."
            )
        else:
            alert_title = "A paid subscription upgrade needs Razorpay reconciliation."
            subject = "Aspirova paid subscription upgrade needs reconciliation"
            reconciliation_sentence = (
                "The customer HAS been charged and HAS local access, but Razorpay is still on the "
                "old plan and will bill the old amount at renewal until this is reconciled."
            )
        text = (
            f"{alert_title}\n\n"
            f"subscription_upgrades.id: {upgrade.id}\n"
            f"razorpay_sub_id: {razorpay_sub_id}\n"
            f"from_plan.key: {from_plan_key}\n"
            f"to_plan.key: {target_plan.key}\n"
            f"Amount paid: ₹{amount_rupees:.2f}\n\n"
            f"{reconciliation_sentence}"
        )
        html = (
            f"<p>{escape(alert_title, quote=True)}</p>"
            "<p>"
            f"subscription_upgrades.id: {escape(str(upgrade.id), quote=True)}<br>"
            f"razorpay_sub_id: {escape(str(razorpay_sub_id), quote=True)}<br>"
            f"from_plan.key: {escape(from_plan_key, quote=True)}<br>"
            f"to_plan.key: {escape(target_plan.key, quote=True)}<br>"
            f"Amount paid: ₹{amount_rupees:.2f}"
            "</p>"
            f"<p>{escape(reconciliation_sentence, quote=True)}</p>"
        )
        send_email(
            to=settings.waitlist_notify_email,
            subject=subject,
            html=html,
            text=text,
            session=db,
            kind="billing_reconciliation",
            identity=upgrade.id,
            user_id=subscription.user_id,
        )
    except Exception:
        logger.exception(
            "founder reconciliation alert failed for subscription upgrade %s", upgrade.id
        )


def _apply_subscription_upgrade(
    db: Session,
    client: razorpay.Client,
    subscription: models.Subscription,
    target_plan: models.Plan,
    upgrade: models.SubscriptionUpgrade,
) -> None:
    # The local entitlement and the Razorpay schedule are independent money/state
    # operations with no shared transaction. Commit local access first: the worst
    # case is a customer has what they paid for and Razorpay needs reconciliation,
    # never a customer who paid and got nothing.
    subscription.plan_id = target_plan.id
    db.commit()

    try:
        client.subscription.edit(
            subscription.razorpay_sub_id,
            {
                "plan_id": target_plan.razorpay_plan_id,
                "schedule_change_at": "cycle_end",
            },
        )
    except Exception:
        logger.exception(
            "Razorpay subscription plan change failed after local upgrade "
            "for subscription %s / upgrade %s",
            subscription.id,
            upgrade.id,
        )
        upgrade.status = "applied_with_error"
        db.commit()
        _send_upgrade_reconciliation_alert(db, subscription, target_plan, upgrade)
        return

    upgrade.status = "applied"
    db.commit()


def _apply_annual_switch(
    db: Session,
    client: razorpay.Client,
    subscription: models.Subscription,
    target_plan: models.Plan,
    upgrade: models.SubscriptionUpgrade,
) -> None:
    # 1. Capture the old monthly Razorpay ID before changing anything so the
    # immediate cancellation always targets the subscription being replaced.
    old_razorpay_sub_id = subscription.razorpay_sub_id

    # 2. Grant locally first: the customer has paid, so access must not depend on
    # a later remote call succeeding. Its existing active status is untouched.
    subscription.plan_id = target_plan.id
    subscription.current_period_end = datetime.now(timezone.utc) + timedelta(days=365)
    subscription.cancel_at_period_end = False
    # v1 deliberately creates a local prepaid annual term, not a new Razorpay
    # recurring subscription. It will not auto-renew; renewal email is handled later.
    db.commit()

    # 3. The prepaid annual replaces the monthly plan now, so cancel immediately
    # rather than allowing Razorpay to collect another monthly charge.
    try:
        client.subscription.cancel(old_razorpay_sub_id, {"cancel_at_cycle_end": 0})
    except Exception:
        logger.exception(
            "Razorpay monthly subscription cancellation failed after local annual switch "
            "for subscription %s / upgrade %s",
            subscription.id,
            upgrade.id,
        )
        # The webhook clears the old ID if Razorpay reported the cancellation
        # there first; then nothing is left to repair.
        db.refresh(subscription, with_for_update=True)
        if subscription.razorpay_sub_id is not None:
            # 5. Do not roll back the annual grant: the customer keeps what they paid
            # for, while the retained old ID permits manual double-billing repair.
            upgrade.status = "applied_with_error"
            db.commit()
            _send_upgrade_reconciliation_alert(
                db,
                subscription,
                target_plan,
                upgrade,
                old_razorpay_sub_id=old_razorpay_sub_id,
            )
            return

    # 4. Null the old ID only after Razorpay confirms cancellation. The resulting
    # subscription.cancelled webhook cannot match and revoke the new annual access.
    subscription.razorpay_sub_id = None
    upgrade.status = "applied"
    db.commit()


@router.post("/payments/upgrade/verify")
def verify_upgrade_payment(
    request: UpgradeVerificationRequest,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict:
    upgrade = db.scalar(
        select(models.SubscriptionUpgrade).where(
            models.SubscriptionUpgrade.razorpay_order_id == request.razorpay_order_id
        )
    )
    if upgrade is None:
        raise HTTPException(status_code=404, detail="Upgrade payment not found")
    if upgrade.user_id != user.id:
        raise HTTPException(status_code=403, detail="This upgrade payment does not belong to you")

    # Use the same lock as order creation/replacement so a payment from an
    # already-open checkout cannot race a newly computed upgrade amount.
    subscription = db.scalar(
        select(models.Subscription)
        .where(models.Subscription.id == upgrade.subscription_id)
        .with_for_update()
    )
    if subscription is None:
        raise RuntimeError(f"subscription upgrade {upgrade.id} has missing referenced records")
    db.refresh(upgrade)

    if upgrade.status in {"applied", "applied_with_error"}:
        return {"status": "upgraded", "amount_paise": upgrade.amount_paise}
    if upgrade.status == "failed":
        raise HTTPException(status_code=409, detail="This upgrade payment is no longer valid")

    client = _razorpay_client()
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": request.razorpay_order_id,
                "razorpay_payment_id": request.razorpay_payment_id,
                "razorpay_signature": request.razorpay_signature,
            }
        )
    except razorpay.errors.SignatureVerificationError as exc:
        upgrade.status = "failed"
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid payment signature") from exc

    target_plan = db.get(models.Plan, upgrade.to_plan_id)
    if target_plan is None:
        raise RuntimeError(f"subscription upgrade {upgrade.id} has missing referenced records")
    if target_plan.key in RETIRED_PLAN_KEYS:
        raise HTTPException(status_code=410, detail="This plan is no longer offered.")

    upgrade.razorpay_payment_id = request.razorpay_payment_id
    upgrade.status = "paid"
    db.commit()
    _apply_subscription_upgrade(db, client, subscription, target_plan, upgrade)

    return {"status": "upgraded", "amount_paise": upgrade.amount_paise}


def _refuse_plan_change(plan_key: str) -> NoReturn:
    """Refuse a plan change on an active subscription: 410 for a retired plan, else 409.

    Razorpay can't modify an active subscription, so upgrades and
    monthly-to-annual switches are closed (see ``PLAN_CHANGE_POLICY_DETAIL``).
    """
    if plan_key in RETIRED_PLAN_KEYS:
        raise HTTPException(status_code=410, detail="This plan is no longer offered.")
    raise HTTPException(status_code=409, detail=PLAN_CHANGE_POLICY_DETAIL)


@router.post("/payments/upgrade/{plan_key}")
def create_subscription_upgrade(
    plan_key: str,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict:
    # db and user stay as dependencies so the route still requires sign-in.
    _refuse_plan_change(plan_key)


@router.post("/payments/switch-to-annual/verify")
def verify_annual_switch_payment(
    request: AnnualSwitchVerificationRequest,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict:
    upgrade = db.scalar(
        select(models.SubscriptionUpgrade).where(
            models.SubscriptionUpgrade.razorpay_order_id == request.razorpay_order_id
        )
    )
    if upgrade is None:
        raise HTTPException(status_code=404, detail="Annual switch payment not found")
    if upgrade.user_id != user.id:
        raise HTTPException(
            status_code=403,
            detail="This annual switch payment does not belong to you",
        )
    if upgrade.kind != "monthly_to_annual_switch":
        raise HTTPException(
            status_code=400,
            detail="This payment is not a monthly-to-annual switch",
        )

    # Serialize payment application with checkout creation/replacement for this
    # subscription before inspecting its current upgrade state.
    subscription = db.scalar(
        select(models.Subscription)
        .where(models.Subscription.id == upgrade.subscription_id)
        .with_for_update()
    )
    if subscription is None:
        raise RuntimeError(f"subscription upgrade {upgrade.id} has missing referenced records")
    db.refresh(upgrade)

    if upgrade.kind != "monthly_to_annual_switch":
        raise HTTPException(
            status_code=400,
            detail="This payment is not a monthly-to-annual switch",
        )
    if upgrade.status in {"applied", "applied_with_error"}:
        return {"status": "switched_to_annual", "amount_paise": upgrade.amount_paise}
    if upgrade.status == "failed":
        raise HTTPException(status_code=409, detail="This annual switch payment is no longer valid")

    client = _razorpay_client()
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": request.razorpay_order_id,
                "razorpay_payment_id": request.razorpay_payment_id,
                "razorpay_signature": request.razorpay_signature,
            }
        )
    except razorpay.errors.SignatureVerificationError as exc:
        upgrade.status = "failed"
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid payment signature") from exc

    target_plan = db.get(models.Plan, upgrade.to_plan_id)
    if target_plan is None:
        raise RuntimeError(f"subscription upgrade {upgrade.id} has missing referenced records")
    if target_plan.key in RETIRED_PLAN_KEYS:
        raise HTTPException(status_code=410, detail="This plan is no longer offered.")

    upgrade.razorpay_payment_id = request.razorpay_payment_id
    upgrade.status = "paid"
    db.commit()
    _apply_annual_switch(db, client, subscription, target_plan, upgrade)

    return {"status": "switched_to_annual", "amount_paise": upgrade.amount_paise}


@router.post("/payments/switch-to-annual/{plan_key}")
def create_annual_switch(
    plan_key: str,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> dict:
    # db and user stay as dependencies so the route still requires sign-in.
    _refuse_plan_change(plan_key)


async def enforce_checkout_limit(user: models.User = Depends(get_current_user)) -> models.User:
    result = await check_rate_limit(
        get_redis(),
        bucket="checkout",
        identifier=str(user.id),
        max_requests=CHECKOUT_PER_MINUTE,
        window_seconds=60,
    )
    if not result.allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests",
            headers={"Retry-After": str(result.retry_after_seconds)},
        )
    return user


@router.post("/payments/checkout/{plan_key}")
def create_checkout(
    plan_key: str,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_checkout_limit),
) -> dict:
    db.execute(select(models.User.id).where(models.User.id == user.id).with_for_update()).one()

    plan = db.scalar(select(models.Plan).where(models.Plan.key == plan_key))
    if plan is None:
        raise HTTPException(status_code=404, detail="Unknown plan")
    if plan.key == "free":
        raise HTTPException(status_code=400, detail="The free plan has no checkout")
    if plan.key in RETIRED_PLAN_KEYS:
        # 410 Gone: the plan existed but is deliberately no longer offered.
        raise HTTPException(status_code=410, detail="This plan is no longer offered.")
    if plan.razorpay_plan_id is None:
        raise HTTPException(
            status_code=503,
            detail=f"Plan '{plan_key}' has not been provisioned on Razorpay yet",
        )

    active_subscription = db.scalar(
        select(models.Subscription)
        .where(
            models.Subscription.user_id == user.id,
            paid_subscription(),
            *active_subscription_filters(),
        )
        .order_by(*active_subscription_order())
        .limit(1)
    )
    if active_subscription is not None:
        if (
            active_subscription.cancel_at_period_end
            and active_subscription.current_period_end is not None
        ):
            period_end = active_subscription.current_period_end.date().isoformat()
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Your current plan is already ending on {period_end}. "
                    "You can subscribe again after that date."
                ),
            )
        raise HTTPException(
            status_code=409,
            detail="Please cancel your current plan before switching plans.",
        )

    client = _razorpay_client()
    total_count = _TOTAL_COUNT_BY_BILLING.get(plan.billing, 12)
    try:
        razorpay_sub = client.subscription.create(
            {
                "plan_id": plan.razorpay_plan_id,
                "total_count": total_count,
                "customer_notify": 1,
                "notes": {"user_id": str(user.id), "plan_key": plan.key},
            }
        )
    except RazorpayNoAnswer as exc:
        # A subscription made without our hearing of it is never opened, so never paid.
        logger.exception("Razorpay did not confirm a new subscription for user %s", user.id)
        raise HTTPException(status_code=502, detail=PROVIDER_NOT_CONFIRMED_DETAIL) from exc

    db.add(
        models.Subscription(
            user_id=user.id,
            plan_id=plan.id,
            status="created",
            razorpay_sub_id=razorpay_sub["id"],
        )
    )
    db.commit()

    return {
        "razorpay_subscription_id": razorpay_sub["id"],
        "razorpay_key_id": get_settings().razorpay_key_id,
    }


@router.post("/payments/webhook", status_code=200)
async def razorpay_webhook(
    request: Request,
    db: Session = Depends(get_db),
    x_razorpay_signature: str | None = Header(None),
) -> dict:
    settings = get_settings()
    if not settings.razorpay_webhook_secret:
        raise HTTPException(status_code=503, detail="Webhook secret not configured")
    if not x_razorpay_signature:
        raise HTTPException(status_code=400, detail="Missing signature")
    if not x_razorpay_signature.isascii():
        raise HTTPException(status_code=400, detail="Invalid signature")

    raw_body = await request.body()
    client = make_razorpay_client(settings.razorpay_key_id, settings.razorpay_key_secret)
    try:
        client.utility.verify_webhook_signature(
            raw_body.decode("utf-8"), x_razorpay_signature, settings.razorpay_webhook_secret
        )
    except (razorpay.errors.SignatureVerificationError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid signature") from exc

    payload = await request.json()
    return await run_in_threadpool(_apply_razorpay_webhook, db, payload)


def _apply_razorpay_webhook(db: Session, payload: dict) -> dict:
    event = payload.get("event", "")
    new_status = _STATUS_BY_EVENT.get(event)
    if new_status is None:
        return {"status": "ignored", "event": event}

    event_payload = payload.get("payload")
    subscription_payload = (
        event_payload.get("subscription") if isinstance(event_payload, dict) else None
    )
    subscription_entity = (
        subscription_payload.get("entity") if isinstance(subscription_payload, dict) else None
    )
    if not isinstance(subscription_entity, dict):
        return {"status": "malformed_payload", "event": event}

    razorpay_sub_id = subscription_entity.get("id")
    if not isinstance(razorpay_sub_id, str):
        return {"status": "malformed_payload", "event": event}

    subscription = db.scalar(
        select(models.Subscription)
        .where(models.Subscription.razorpay_sub_id == razorpay_sub_id)
        .with_for_update()
    )
    if subscription is None:
        # Not one we created a local row for (e.g. a webhook retried after
        # a DB issue, or a subscription created outside this app) -
        # acknowledge so Razorpay doesn't keep retrying, but there is
        # nothing local to update.
        return {"status": "no_matching_subscription", "razorpay_sub_id": razorpay_sub_id}

    # Razorpay can redeliver and reorder webhooks; do not resurrect a
    # terminal subscription or rewind the local billing period.
    if subscription.status in _TERMINAL_STATUSES:
        return {"status": "ignored_terminal", "event": event}

    annual_switch = db.scalar(
        select(models.SubscriptionUpgrade)
        .where(
            models.SubscriptionUpgrade.subscription_id == subscription.id,
            models.SubscriptionUpgrade.kind == "monthly_to_annual_switch",
            models.SubscriptionUpgrade.status.in_(("paid", "applied_with_error")),
        )
        .limit(1)
    )
    if annual_switch is not None:
        # The customer has paid for annual, so this ID is only the old monthly plan
        # waiting to be cancelled. Its messages must not change the annual access.
        if new_status in _TERMINAL_STATUSES:
            subscription.razorpay_sub_id = None
            if annual_switch.status == "applied_with_error":
                annual_switch.status = "applied"
            db.commit()
        logger.info("Old monthly plan of subscription %s: %s", subscription.id, event)
        return {"status": "ignored_replaced_plan", "event": event}

    event_time = _webhook_event_time(payload.get("created_at"))
    # Terminal events always apply: dropping a cancellation could leave paid access
    # forever, and the terminal guard prevents a later charge from undoing it.
    if (
        new_status not in _TERMINAL_STATUSES
        and event_time is not None
        and subscription.last_webhook_event_at is not None
        and event_time < subscription.last_webhook_event_at
    ):
        logger.info("Ignoring stale webhook for subscription %s: %s", subscription.id, event)
        return {"status": "ignored_stale", "event": event}
    if event_time is None:
        logger.warning(
            "Webhook has no usable created_at for subscription %s: %s", subscription.id, event
        )

    previous_status = subscription.status
    subscription.status = new_status
    current_end = subscription_entity.get("current_end")
    if current_end:
        incoming_period_end = datetime.fromtimestamp(current_end, tz=timezone.utc)
        if (
            subscription.current_period_end is None
            or incoming_period_end > subscription.current_period_end
        ):
            subscription.current_period_end = incoming_period_end

    if event_time is not None and (
        subscription.last_webhook_event_at is None
        or event_time > subscription.last_webhook_event_at
    ):
        subscription.last_webhook_event_at = event_time

    db.commit()

    if previous_status != new_status and new_status in {"active", "past_due"}:
        _send_subscription_status_email(db, subscription, new_status)

    return {"status": "ok", "event": event}
