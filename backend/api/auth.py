"""Supabase Auth verification. Delegates token validation to Supabase's own
/auth/v1/user endpoint rather than verifying the JWT locally - simpler and
safer to get right for Phase 1 than hand-rolling signature verification
against a signing scheme we have not yet confirmed (HS256 secret vs JWKS)
for this specific project. One extra network call per authenticated
request is an acceptable Phase-1 cost (Doc 02 sec 5: scale by measured
trigger - revisit with local JWT verification + caching only if this is
ever shown to matter).

A shared HTTP client reuses connections to Supabase across requests.
"""

import logging
import re
import unicodedata
import uuid

import httpx
from fastapi import Depends, Header, HTTPException
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from api.deps import get_db
from core import models
from core.config import get_settings

logger = logging.getLogger(__name__)

# Three base64url parts. Anything else is not a token, and some characters could
# not even be sent on to Supabase.
_JWT = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}")

# Renders FOR KEY SHARE (see get_current_user).
_KEY_SHARE = {"read": True, "key_share": True}

_supabase_http = httpx.Client(
    timeout=5.0,
    limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=30.0),
)
_DEAD_CONNECTION_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)


def _get_supabase_user(url: str, headers: dict[str, str]) -> httpx.Response:
    try:
        return _supabase_http.get(url, headers=headers)
    except _DEAD_CONNECTION_ERRORS:
        # The server may close a pooled connection between requests; retry once on a fresh one.
        return _supabase_http.get(url, headers=headers)


def _provider_display_name(auth_user: dict) -> str | None:
    metadata = auth_user.get("user_metadata")
    if not isinstance(metadata, dict):
        return None
    name = next(
        (metadata[key] for key in ("full_name", "name") if isinstance(metadata.get(key), str)),
        None,
    )
    if name is None:
        return None
    # Whitespace first, so a newline between two names becomes a space, not a join.
    name = " ".join(name.split())
    name = "".join(char for char in name if unicodedata.category(char) != "Cc").strip()
    if not name or "@" in name or len(name) > 80:
        return None
    return name


def get_current_user(
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
) -> models.User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1]
    if len(token) > 8_192 or not _JWT.fullmatch(token):
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    settings = get_settings()
    try:
        response = _get_supabase_user(
            f"{settings.supabase_url}/auth/v1/user",
            headers={
                "Authorization": f"Bearer {token}",
                "apikey": settings.supabase_anon_key,
            },
        )
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail="Auth service unavailable") from exc

    if response.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    try:
        auth_user = response.json()
        user_id = uuid.UUID(auth_user["id"])
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid or expired token") from None

    confirmation_known = "email_confirmed_at" in auth_user or "confirmed_at" in auth_user
    confirmed = any(
        auth_user.get(key) for key in ("email_confirmed_at", "confirmed_at", "phone_confirmed_at")
    )
    if auth_user.get("is_anonymous") is True or (confirmation_known and not confirmed):
        raise HTTPException(status_code=403, detail="email_unverified")

    # FOR KEY SHARE: deletion's FOR UPDATE waits for in-flight requests and new
    # requests wait for it, but a user's parallel requests never block each other
    # (FOR UPDATE here serialized every page's API calls). Reload even if this
    # session already holds an identity-map copy from before the tombstone.
    user = db.get(models.User, user_id, populate_existing=True, with_for_update=_KEY_SHARE)
    if user is None:
        # First authenticated request from this Supabase Auth user - mirror
        # them into our users table (Doc 03 sec 4.1: users.id matches
        # auth.users.id).
        db.execute(
            insert(models.User)
            .values(
                id=user_id,
                email=auth_user.get("email"),
                display_name=_provider_display_name(auth_user),
            )
            .on_conflict_do_nothing()
        )
        db.commit()
        user = db.get(models.User, user_id, populate_existing=True, with_for_update=_KEY_SHARE)
        if user is None:
            logger.warning("Account mirror conflict for user id %s", user_id)
            raise HTTPException(status_code=409, detail="Account conflict. Please contact support.")

    if user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="account_deleted")
    return user
