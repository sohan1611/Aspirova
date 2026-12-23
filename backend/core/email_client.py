"""Public mail seam: durable outbox by default, transport only with a lease."""

import logging
import uuid
from email.utils import parseaddr

import httpx
from sqlalchemy.orm import Session

from core import email_policy
from core.config import Settings, get_settings
from core.email_outbox import ProviderResult

logger = logging.getLogger(__name__)
CLOUDFLARE_API = "https://api.cloudflare.com/client/v4/accounts"
CLOUDFLARE_RECIPIENT_LISTS = ("delivered", "queued", "permanent_bounces", "suppressed_recipients")
CLOUDFLARE_HEADERS = {
    "auto-submitted",
    "list-id",
    "list-unsubscribe",
    "list-unsubscribe-post",
    "precedence",
}
CLOUDFLARE_ERRORS = {
    10000: "Email sending resource not found",
    10001: "Invalid email request",
    10002: "Email service error",
    10003: "Email operation unavailable",
    10004: "Email rate or daily limit reached",
    10100: "Email authentication service unavailable",
    10101: "Email API credentials rejected",
    10102: "Email API permission denied",
    10103: "Email API token type rejected",
    10105: "Account cannot use Email Sending",
    10200: "Email exceeds size limit",
    10201: "Email content length missing",
    10202: "Invalid email content",
    10203: "Email Sending is disabled",
    10204: "Email sender is not configured",
    10205: "Email suppressed by provider",
    10206: "Email Sending setup is still in progress",
    10207: "Email Sending is suspended",
    10208: "Email recipient is restricted by the account plan",
}


def send_email(
    to: str,
    subject: str,
    html: str,
    text: str,
    headers: dict[str, str] | None = None,
    *,
    session: Session | None = None,
    kind: str = "transactional",
    identity: object = None,
    user_id: uuid.UUID | None = None,
    receipts: list[dict] | None = None,
) -> bool:
    from core import email_outbox

    active = email_outbox.current_submission.get()
    if active is None:
        # Stable content identity covers older API/founder callers. Callers with
        # a domain event provide its ID instead; retries always reuse stored bytes.
        identity = identity if identity is not None else [subject, html, text, headers]
        if session is not None:
            return email_outbox.send(
                session,
                send_email,
                to,
                subject,
                html,
                text,
                headers=headers,
                kind=kind,
                identity=identity,
                user_id=user_id,
                receipts=receipts,
            )
        from core.db import make_engine

        engine = make_engine()
        try:
            with Session(engine) as db:
                return email_outbox.send(
                    db,
                    send_email,
                    to,
                    subject,
                    html,
                    text,
                    headers=headers,
                    kind=kind,
                    identity=identity,
                    user_id=user_id,
                    receipts=receipts,
                )
        finally:
            engine.dispose()

    active.result = _transport(active.payload, active.key, active.provider, active.kind)
    return active.result.provider_id is not None and not active.result.hard_bounced


def _transport(
    payload: dict, key: str, provider: str = "resend", kind: str = "transactional"
) -> ProviderResult:
    settings = get_settings()
    if provider == "cloudflare":
        return _send_cloudflare(payload, settings, kind)
    if not (settings.resend_api_key and settings.resend_from_email):
        return ProviderResult(code=503, message="Email provider is not configured")
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.resend_api_key}", "Idempotency-Key": key},
            json=payload,
            timeout=20,
        )
    except (httpx.TransportError, OSError):
        return ProviderResult()
    try:
        data = response.json()
    except ValueError:
        data = {}
    if 200 <= response.status_code < 300 and isinstance(data, dict) and data.get("id"):
        return ProviderResult(code=response.status_code, provider_id=str(data["id"]))
    # Vendor messages may echo the submitted body, credentials or recipient.
    # Expose only known provider categories and a safe explanation, never raw text.
    name = data.get("name") if isinstance(data, dict) else None
    messages = {
        "validation_error": "validation_error: Invalid email address or email payload",
        "missing_required_field": "missing_required_field: Required email field is missing",
        "invalid_access": "invalid_access: Provider credentials or permissions rejected",
        "restricted_api_key": "restricted_api_key: Provider key cannot send this email",
        "rate_limit_exceeded": "rate_limit_exceeded: Provider rate limit exceeded",
        "daily_quota_exceeded": "daily_quota_exceeded: Provider daily quota exhausted",
        "invalid_idempotent_request": "invalid_idempotent_request: Key payload conflict",
        "concurrent_idempotent_requests": "concurrent_idempotent_requests: Request in progress",
    }
    message = messages.get(name, f"Provider HTTP {response.status_code}; details redacted")
    return ProviderResult(
        code=response.status_code,
        message=message,
        retry_after=response.headers.get("Retry-After"),
    )


def _cloudflare_payload(payload: dict, settings: Settings, kind: str) -> dict:
    fallback_name, fallback_address = parseaddr(
        payload.get("from") or _format_from(settings.resend_from_name, settings.resend_from_email)
    )
    main_address = settings.email_from_address.strip() or fallback_address
    name = settings.email_from_name.strip() or fallback_name
    digest_address = settings.email_digest_from_address.strip()
    use_digest_sender = bool(digest_address and email_policy.provider_group(kind) == "digest")
    address = digest_address if use_digest_sender else main_address
    body = {
        field: payload[field] for field in ("to", "subject", "html", "text") if field in payload
    }
    body["from"] = {"address": address, "name": name} if name else address
    headers = {
        name: value
        for name, value in payload.get("headers", {}).items()
        if name.lower() in CLOUDFLARE_HEADERS or name.lower().startswith("x-")
    }
    if headers:
        body["headers"] = headers
    if use_digest_sender:
        body["reply_to"] = main_address
    elif payload.get("reply_to"):
        body["reply_to"] = payload["reply_to"]
    return body


def _has_recipient(result: dict, field: str, recipient: str) -> bool:
    addresses = result.get(field)
    return isinstance(addresses, list) and any(
        isinstance(address, str) and address.strip().lower() == recipient for address in addresses
    )


def _configured_cloudflare_payload(payload: dict, settings: Settings, kind: str) -> dict | None:
    body = _cloudflare_payload(payload, settings, kind)
    if (
        settings.cloudflare_email_account_id.strip()
        and settings.cloudflare_email_api_token.strip()
        and body["from"]
        and (not isinstance(body["from"], dict) or body["from"]["address"])
        and body.get("reply_to", True)
    ):
        return body
    return None


def _send_cloudflare(payload: dict, settings: Settings, kind: str) -> ProviderResult:
    body = _configured_cloudflare_payload(payload, settings, kind)
    if body is None:
        return ProviderResult(code=503, message="Email provider is not configured", uncertain=False)
    try:
        response = httpx.post(
            f"{CLOUDFLARE_API}/{settings.cloudflare_email_account_id.strip()}/email/sending/send",
            headers={"Authorization": f"Bearer {settings.cloudflare_email_api_token.strip()}"},
            json=body,
            timeout=20,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        return ProviderResult(message="Could not connect to email provider", uncertain=False)
    except (httpx.TransportError, OSError):
        return ProviderResult()
    try:
        data = response.json()
    except ValueError:
        data = None
    response_type = type(data).__name__
    if not isinstance(data, dict):
        data = {}
    status = response.status_code
    result = data.get("result")
    if status == 200 and data.get("success") is True and isinstance(result, dict):
        recipient = payload["to"][0].strip().lower()
        if _has_recipient(result, "suppressed_recipients", recipient):
            return ProviderResult(
                code=status,
                message="Email suppressed by provider",
                suppressed=True,
                uncertain=False,
            )
        message_id = result.get("message_id")
        provider_id = (
            message_id if isinstance(message_id, str) and message_id.strip("<> \t\r\n") else None
        )
        if _has_recipient(result, "permanent_bounces", recipient):
            return ProviderResult(
                code=status,
                provider_id=provider_id,
                message="Provider reported a hard bounce",
                hard_bounced=True,
                uncertain=False,
            )
        if provider_id and (
            _has_recipient(result, "delivered", recipient)
            or _has_recipient(result, "queued", recipient)
        ):
            return ProviderResult(code=status, provider_id=provider_id, uncertain=False)
    if status == 200:
        fields = ("message_id", *CLOUDFLARE_RECIPIENT_LISTS)
        shape = {}
        if isinstance(result, dict):
            for field in fields:
                value = result.get(field)
                shape[field] = len(value) if isinstance(value, list) else type(value).__name__
        logger.warning(
            "Cloudflare Email acceptance uncertain. Response type=%s success=%s result type=%s fields=%s",
            response_type,
            data.get("success") is True,
            type(result).__name__,
            shape,
        )
    errors = data.get("errors")
    vendor_code = (
        next(
            (
                error["code"]
                for error in errors
                if isinstance(error, dict)
                and type(error.get("code")) is int
                and error["code"] in CLOUDFLARE_ERRORS
            ),
            None,
        )
        if isinstance(errors, list)
        else None
    )
    return ProviderResult(
        code=status,
        vendor_code=vendor_code,
        message=CLOUDFLARE_ERRORS.get(
            vendor_code, f"Cloudflare Email HTTP {status}; details redacted"
        ),
        retry_after=response.headers.get("Retry-After"),
        uncertain=status == 408 or not 400 <= status < 500,
        suppressed=status == 400 and vendor_code == 10205,
    )


def _format_from(name: str, email: str) -> str:
    """Return a display-name From header when one is configured."""
    if "<" in email:
        return email

    if not name.strip():
        return email

    if any(character in name for character in ',;:<>@"'):
        return f'"{name}" <{email}>'

    return f"{name} <{email}>"
