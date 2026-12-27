"""FastAPI application: middleware stack, router registration and /health.

This is the ASGI entry point Render starts (``uvicorn api.main:app``).
"""

import json
import os

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, TimeoutError as PoolTimeoutError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api import (
    account,
    bookmarks,
    calendar,
    career_calendar,
    company,
    copilot,
    csp_reports,
    delivery,
    digest,
    dream_companies,
    email_samples,
    facets,
    feed,
    for_you,
    funnel,
    home,
    notifications,
    opportunity,
    payments,
    plans,
    programme_watches,
    programmes,
    referral,
    reports,
    resume,
    saved_searches,
    search,
    search_related,
    sitemap,
    stats,
    trending,
    trust,
    waitlist,
)
from api.middleware import (
    BodyLimitMiddleware,
    PrivateCacheMiddleware,
    RateLimitMiddleware,
    ReadCacheMiddleware,
    TimingMiddleware,
)
from core.config import get_settings
from core.unsubscribe import key_fingerprint

settings = get_settings()

RELEASE_HEADER = "X-Aspirova-Release"

# On every response. This host also serves a few HTML pages (unsubscribe,
# delivery health), and none of them may be framed or have its base changed.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class ResponseHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[RELEASE_HEADER] = (
                    os.environ.get("RENDER_GIT_COMMIT")
                    or os.environ.get("ASPIROVA_RELEASE_SHA")
                    or "dev"
                )
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class AspirovaAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Stamp preflight responses and 500s handled by Starlette itself.
        return ResponseHeadersMiddleware(super().build_middleware_stack())


# The interactive docs load scripts from a third-party CDN, so they stay local.
_docs = {} if settings.env != "production" else {"docs_url": None, "redoc_url": None}
app = AspirovaAPI(title="Aspirova API", version="0.1.0", **_docs)

# Order matters: Starlette makes the LAST-added user middleware the outermost
# one. ReadCache and RateLimit are added first (innermost -> middle), then
# Timing (wraps both, so every response gets X-Total-Time-Ms/X-DB-Time-Ms,
# including a 429 or a cache hit), then CORSMiddleware last so it wraps
# everything - a 429 or a cached response must still pass through CORS on
# the way out (Doc handoffs/PHASE-2-HANDOFF.md sec 11.5), or the browser
# hides it as a CORS failure.
app.add_middleware(ReadCacheMiddleware)
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(PrivateCacheMiddleware)
app.add_middleware(TimingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
    expose_headers=[RELEASE_HEADER],
)

app.include_router(feed.router)
app.include_router(for_you.router)
app.include_router(home.router)
app.include_router(account.router)
app.include_router(search.router)
app.include_router(search_related.router)
app.include_router(opportunity.router)
app.include_router(company.router)
app.include_router(bookmarks.router)
app.include_router(saved_searches.router)
app.include_router(notifications.router)
app.include_router(digest.router)
app.include_router(copilot.router)
app.include_router(dream_companies.router)
app.include_router(email_samples.router)
app.include_router(facets.router)
app.include_router(resume.router)
app.include_router(payments.router)
app.include_router(plans.router)
app.include_router(programmes.router)
app.include_router(calendar.router)
app.include_router(career_calendar.router)
app.include_router(programme_watches.router)
app.include_router(referral.router)
app.include_router(reports.router)
app.include_router(csp_reports.router)
app.include_router(sitemap.router)
app.include_router(stats.router)
app.include_router(trust.router)
app.include_router(trending.router)
app.include_router(funnel.router)
app.include_router(waitlist.router)
app.include_router(delivery.router)


@app.exception_handler(PoolTimeoutError)
async def database_busy(_request: Request, _exc: PoolTimeoutError) -> JSONResponse:
    """Every connection is in use. Say so quickly, so callers can fall back or try again."""
    return JSONResponse(
        {"detail": "Aspirova is busy right now. Please try again in a few seconds."},
        status_code=503,
        headers={"Retry-After": "5", "Cache-Control": "no-store"},
    )


# Values the database cannot store: a null character (psycopg refuses it before
# sending, so without a state), a number too large for its column, broken Unicode.
_UNSTORABLE_VALUE_STATES = {None, "22003", "22021", "22P02", "22P05"}


@app.exception_handler(DataError)
async def unstorable_value(_request: Request, exc: DataError) -> JSONResponse:
    """The caller sent a value no row can hold. Any other data error is our bug."""
    if getattr(exc.orig, "sqlstate", None) not in _UNSTORABLE_VALUE_STATES:
        raise exc
    return JSONResponse(
        {"detail": "The request contains a value that is not allowed."},
        status_code=422,
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> Response:
    """Say what is wrong without repeating what was sent.

    FastAPI's own handler echoes the input, and fails on input JSON cannot
    carry back, such as infinity or half of a surrogate pair.
    """
    errors = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return Response(json.dumps({"detail": errors}), status_code=422, media_type="application/json")


@app.get("/health")
async def health() -> dict[str, str]:
    # async on purpose: a sync handler waits for a worker thread, and when a burst
    # of requests holds every thread waiting for a DB connection, Render's 5 s
    # health check times out and restarts a working instance (2026-11-10 outage).
    # This handler does no I/O, so it runs on the event loop and always answers.
    # Safe to expose: this is only a truncated hash of the domain-derived key,
    # not key material. Digest workers compare it before sending so mismatched
    # GitHub Actions/Render secrets fail the run instead of mailing broken links.
    return {
        "status": "ok",
        "env": settings.env,
        "unsubscribe_key": key_fingerprint(),
    }
