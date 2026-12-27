"""Referral invite-code service and complimentary reward grant."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from secrets import choice
from typing import Literal
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import models
from core.timeutil import as_utc

INVITE_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
INVITE_CODE_LENGTH = 8
MAX_INVITE_CODE_ATTEMPTS = 10
DEFAULT_REWARD_PLAN_KEY = "pro_lite_monthly"
DEFAULT_REWARD_DAYS = 30
REFERRAL_CLAIM_WINDOW = timedelta(days=7)
REFERRAL_REWARDS_PER_YEAR = 12

ReferralReason = Literal[
    "ok", "already_referred", "self_referral", "unknown_code", "not_new", "unverified"
]


@dataclass(frozen=True)
class ReferralResult:
    referred: bool
    reason: ReferralReason


def canonical_mailbox(email: str | None) -> str | None:
    local, _, domain = (email or "").strip().lower().partition("@")
    local = local.partition("+")[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.replace(".", "")
        domain = "gmail.com"
    if not local or not domain or "@" in domain:
        return None
    return f"{local}@{domain}"


def _generate_invite_code() -> str:
    return "".join(choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def get_or_create_invite_code(db: Session, user: models.User) -> str:
    """Return the user's stable invite code, creating one lazily if needed."""
    if user.invite_code:
        return user.invite_code

    for _attempt in range(MAX_INVITE_CODE_ATTEMPTS):
        code = _generate_invite_code()
        if resolve_code(db, code) is not None:
            continue

        user.invite_code = code
        try:
            db.add(user)
            db.commit()
        except IntegrityError:
            db.rollback()
            db.refresh(user)
            if user.invite_code:
                return user.invite_code
            continue

        return code

    raise RuntimeError("could not allocate a unique invite code")


def resolve_code(db: Session, code: str) -> models.User | None:
    """Resolve an invite code case-insensitively."""
    referrer, _ = _lock_referral_users(db, code)
    return referrer


def _lock_referral_users(
    db: Session, code: str, claimant_id: UUID | None = None
) -> tuple[models.User | None, models.User | None]:
    normalized = code.strip().lower()
    if not normalized:
        return None, None

    # UUID order serializes reciprocal claims. FOR NO KEY UPDATE conflicts with
    # deletion and other claims, but allows authentication's FOR KEY SHARE.
    matches = func.lower(models.User.invite_code) == normalized
    rows = db.execute(
        select(models.User, matches)
        .where(models.User.deleted_at.is_(None), or_(matches, models.User.id == claimant_id))
        .order_by(models.User.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    referrer = claimant = None
    for user, matches_code in rows:
        if matches_code:
            referrer = user
        if user.id == claimant_id:
            claimant = user
    return referrer, claimant


def grant_comp_pro(
    db: Session,
    referrer: models.User,
    *,
    days: int = DEFAULT_REWARD_DAYS,
    plan_key: str = DEFAULT_REWARD_PLAN_KEY,
) -> models.Subscription:
    """Add a bounded complimentary Pro Lite subscription; caller commits."""
    plan = db.scalar(select(models.Plan).where(models.Plan.key == plan_key))
    if plan is None:
        raise RuntimeError(
            f"the '{plan_key}' plan row is missing - run scripts/seed_plans.py "
            "before referral rewards"
        )

    subscription = models.Subscription(
        user_id=referrer.id,
        plan_id=plan.id,
        status="active",
        razorpay_sub_id=None,
        current_period_end=datetime.now(timezone.utc) + timedelta(days=days),
    )
    db.add(subscription)
    return subscription


def _recent_rewards(db: Session, referrer: models.User, now: datetime) -> int:
    return db.scalar(
        select(func.count(models.Subscription.id)).where(
            models.Subscription.user_id == referrer.id,
            models.Subscription.razorpay_sub_id.is_(None),
            models.Subscription.created_at >= now - timedelta(days=365),
        )
    )


def record_referral(db: Session, new_user: models.User, code: str) -> ReferralResult:
    """Set a user's referrer once and grant any eligible reward in the same commit."""
    referrer, locked_user = _lock_referral_users(db, code, new_user.id)
    if referrer is None:
        return ReferralResult(referred=False, reason="unknown_code")
    mailbox = canonical_mailbox(locked_user.email) if locked_user else None
    if locked_user is None or mailbox is None:
        return ReferralResult(referred=False, reason="unverified")
    if referrer.id == locked_user.id or mailbox == canonical_mailbox(referrer.email):
        return ReferralResult(referred=False, reason="self_referral")
    if locked_user.referred_by is not None:
        return ReferralResult(referred=False, reason="already_referred")

    now = datetime.now(timezone.utc)
    created_at = as_utc(locked_user.created_at) if locked_user.created_at is not None else None
    if created_at is None or not now - REFERRAL_CLAIM_WINDOW <= created_at <= now:
        return ReferralResult(referred=False, reason="not_new")
    previous = db.scalars(select(models.User.email).where(models.User.referred_by == referrer.id))
    if any(canonical_mailbox(email) == mailbox for email in previous):
        return ReferralResult(referred=False, reason="already_referred")

    locked_user.referred_by = referrer.id
    if _recent_rewards(db, referrer, now) < REFERRAL_REWARDS_PER_YEAR:
        grant_comp_pro(db, referrer)
    db.commit()
    return ReferralResult(referred=True, reason="ok")
