"""ASGI middleware for the public read surfaces: per-IP rate limiting, a
tiered-TTL read cache, and latency instrumentation (Doc handoffs/
PHASE-2-HANDOFF.md sec 11 and sec 3/6).

All three are registered in api/main.py BEFORE CORSMiddleware is added -
Starlette makes the LAST-added middleware the outermost one, so that
ordering keeps CORS wrapping everything else. A 429 or a cached response
must still pass through CORS on its way out, or the browser treats it as a
CORS failure and hides the real status/body from the caller entirely.

The cache check happens here, in middleware, rather than in a route
dependency, specifically so a hit never reaches api/deps.get_db - the
"serves without a DB query" acceptance check (sec 11.7) depends on the
cache being resolved before FastAPI's dependency injection (and therefore
the DB session) ever runs. Middleware wraps the whole router, so this holds
regardless of where a dependency would otherwise sit in a route's chain.

TimingMiddleware wraps RateLimit and Cache (added after both, before CORS -
same ordering rule) so X-Total-Time-Ms/X-DB-Time-Ms land on every response,
including a 429 and a cache hit - a cache hit's X-DB-Time-Ms should come
back near zero, which is the empirical proof of the "no DB query" claim
above, not just an assertion of it.
"""

import logging
import time
from collections.abc import Iterable, Iterator
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi.routing import APIRoute
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.cache import build_cache_key, cache_get, cache_set
from core.config import get_settings
from core.db_timing import end_request, start_request
from core.ratelimit import check_rate_limit
from core.redis_client import get_redis

logger = logging.getLogger(__name__)

_ROUTE_QUERY_PARAM_CACHE: dict[tuple[str, str], set[str] | None] = {}

# path prefix -> (bucket name, settings attribute holding the per-minute limit)
_IP_RATE_LIMITED_ROUTES: tuple[tuple[str, str, str], ...] = (
    ("/digest/sample", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/feed", "feed_search", "rate_limit_ip_feed_search_per_minute"),
    ("/for-you", "feed_search", "rate_limit_ip_feed_search_per_minute"),
    ("/search", "feed_search", "rate_limit_ip_feed_search_per_minute"),
    ("/trending", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/opportunity/", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/programme/", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/programmes", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/calendar", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/company/", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/companies", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/facets", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/plans", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    (
        "/sitemap-opportunities",
        "opportunity",
        "rate_limit_ip_opportunity_per_minute",
    ),
    (
        "/sitemap-companies",
        "opportunity",
        "rate_limit_ip_opportunity_per_minute",
    ),
    ("/trust", "opportunity", "rate_limit_ip_opportunity_per_minute"),
    ("/stats", "opportunity", "rate_limit_ip_opportunity_per_minute"),
)

_CACHEABLE_PREFIXES = (
    "/digest/sample",
    "/calendar",
    "/feed",
    "/for-you",
    "/search",
    "/trending",
    "/opportunity/",
    "/programme/",
    "/programmes",
    "/company/",
    "/companies",
    "/facets",
    "/plans",
    "/sitemap-opportunities",
    "/sitemap-companies",
    "/stats",
    "/trust",
)

_LONG_CACHE_PREFIXES = (
    "/digest/sample",
    "/sitemap-opportunities",
    "/sitemap-companies",
    "/companies",
    "/programme/",
    "/programmes",
    "/facets",
    "/plans",
)

_LONG_CACHE_CONTROL = "public, max-age=3600, s-maxage=21600, stale-while-revalidate=86400"
_STATS_CACHE_CONTROL = "public, max-age=300, s-maxage=900, stale-while-revalidate=3600"
_READ_CACHE_CONTROL = "public, max-age=120, s-maxage=900, stale-while-revalidate=3600"
_PRIVATE_CACHE_CONTROL = "private, no-store"

_PRIVATE_PREFIXES = (
    "/account",
    "/admin",
    "/bookmarks",
    "/career-calendar",
    "/copilot",
    "/delivery-health",
    "/dream-companies",
    "/email/webhook",
    "/home/desk",
    "/notifications",
    "/payments",
    "/referral",
    "/reports",
    "/resume",
    "/saved-searches",
)


def _private_request(request: Request) -> bool:
    path = request.url.path
    return (
        "authorization" in request.headers
        or (path.startswith("/calendar/") and path.rstrip("/") != "/calendar/coverage")
        or any(path == prefix or path.startswith(prefix + "/") for prefix in _PRIVATE_PREFIXES)
    )


# Where Cloudflare says every request from a Worker to another zone comes from:
# https://developers.cloudflare.com/fundamentals/reference/http-headers/
_WORKER_ADDRESS = "2a06:98c0:3600::103"


def _address_key(value: str) -> str | None:
    """One key per visitor: an IPv4 address, or the /64 network of an IPv6 one.

    A single IPv6 connection owns a whole /64, so counting each of its
    addresses separately would give one visitor an unlimited supply."""
    try:
        address = ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is None:
            return str(ip_network((address, 64), strict=False))
        address = address.ipv4_mapped
    return str(address)


def client_ip(request: Request) -> str:
    """The visitor's address, as the rate-limit key.

    Render sits behind Cloudflare, which sets CF-Connecting-IP itself and
    refuses requests that arrive with their own. X-Forwarded-For can carry
    whatever the caller sent, so it is only the fallback for a deployment
    without that header (local runs, or a change of host)."""
    direct = request.client.host if request.client else "unknown"
    for value in (
        request.headers.get("cf-connecting-ip", ""),
        request.headers.get("x-forwarded-for", "").split(",")[0],
    ):
        if key := _address_key(value):
            return key
    return _address_key(direct) or direct


def _is_own_site(request: Request) -> bool:
    """True for pages our own Cloudflare Worker is rendering.

    Cloudflare sends every cross-zone Worker request from one fixed address
    and names the Worker's zone in CF-Worker. Both must match: the address
    cannot be sent from outside, and the zone tells our Worker from others."""
    return (
        request.headers.get("cf-connecting-ip") == _WORKER_ADDRESS
        and request.headers.get("cf-worker", "").lower() == get_settings().site_worker_zone
    )


def _match_rate_limit(path: str) -> tuple[str, str] | None:
    for prefix, bucket, limit_attr in _IP_RATE_LIMITED_ROUTES:
        if path == prefix or path.startswith(prefix):
            return bucket, limit_attr
    return None


def _is_cacheable(path: str) -> bool:
    # Watch subroutes are private; coverage is public and uses /calendar's TTL.
    if path.startswith("/calendar/") and path != "/calendar/coverage":
        return False
    return any(
        path.rstrip("/") == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/")
        for prefix in _CACHEABLE_PREFIXES
    )


def _declared_query_param_names(route: APIRoute) -> set[str] | None:
    query_params = getattr(getattr(route, "dependant", None), "query_params", None)
    if query_params is None:
        return None

    names: set[str] = set()
    for field in query_params:
        name = getattr(field, "alias", None) or getattr(field, "name", None)
        if not name:
            return None
        names.add(str(name))
    return names


def _iter_api_routes(routes: Iterable[object]) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue

        nested = getattr(route, "routes", None)
        if nested is None:
            original = getattr(route, "original_router", None)
            nested = getattr(original, "routes", None)
        if nested:
            yield from _iter_api_routes(nested)


def _allowed_cache_query_params(request: Request) -> set[str] | None:
    try:
        for route in _iter_api_routes(request.app.routes):
            match, _child_scope = route.matches(request.scope)
            if match != Match.FULL:
                continue

            route_path = getattr(route, "path", None)
            if not isinstance(route_path, str):
                return None

            cache_key = (request.method, route_path)
            if cache_key not in _ROUTE_QUERY_PARAM_CACHE:
                _ROUTE_QUERY_PARAM_CACHE[cache_key] = _declared_query_param_names(route)
            return _ROUTE_QUERY_PARAM_CACHE[cache_key]
    except Exception:
        return None
    return None


def _is_long_cache_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix) for prefix in _LONG_CACHE_PREFIXES)


def _cache_ttl_seconds(path: str) -> int:
    settings = get_settings()
    if _is_long_cache_path(path):
        return settings.long_cache_ttl_seconds
    if path == "/trust":
        return 3600
    if path == "/stats":
        return settings.stats_cache_ttl_seconds
    return settings.read_cache_ttl_seconds


def _cache_control_header(path: str) -> str:
    if _is_long_cache_path(path):
        return _LONG_CACHE_CONTROL
    if path == "/trust":
        return "public, max-age=3600, s-maxage=3600"
    if path == "/stats":
        return _STATS_CACHE_CONTROL
    return _READ_CACHE_CONTROL


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-visitor limits on every route except /health. Public reads and CSP
    reporting have their own buckets; everything else shares a generous
    default, so no route is ever unlimited. Tighter per-user write limits are
    route dependencies (api/bookmarks.py and others): they need the
    *authenticated* user, which only exists after FastAPI's dependency
    injection has already run, so they cannot be enforced at this ASGI layer.

    Pages our own site renders all arrive from one address. They get a
    separate, much larger bucket, so a burst from one visitor cannot use up
    the allowance every other visitor's pages depend on."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if path == "/health":
            return await call_next(request)

        match = None
        if _is_own_site(request):
            match = ("own_site", "rate_limit_own_site_per_minute")
        elif request.method == "GET":
            match = _match_rate_limit(path)
        elif request.method == "POST" and path == "/csp-report":
            match = ("csp_report", "rate_limit_ip_csp_report_per_minute")

        bucket, limit_attr = match or ("default", "rate_limit_ip_default_per_minute")
        settings = get_settings()
        max_requests = getattr(settings, limit_attr)

        result = await check_rate_limit(
            get_redis(),
            bucket=bucket,
            identifier=client_ip(request),
            max_requests=max_requests,
            window_seconds=60,
        )
        if not result.allowed:
            return JSONResponse(
                {"detail": "Too many requests"},
                status_code=429,
                headers={"Retry-After": str(result.retry_after_seconds)},
            )
        return await call_next(request)


class BodyLimitMiddleware:
    """Refuse request bodies larger than any real client sends.

    Checks the declared length first, then counts what actually arrives, so
    a missing or wrong Content-Length does not get a large body into memory.
    The body is read here and handed on whole: every route reads all of it
    anyway, and an error raised midway through BaseHTTPMiddleware's receive
    reaches the client as a 400 or 500 instead of a 413."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope) if scope["type"] == "http" else {}
        if "content-length" not in headers and "transfer-encoding" not in headers:
            await self.app(scope, receive, send)
            return

        limit = get_settings().max_request_body_bytes
        declared = headers.get("content-length", "")
        body = bytearray()
        more = True
        # Python refuses to read a number of thousands of digits.
        too_large = declared.isdecimal() and (len(declared) > 18 or int(declared) > limit)
        while more and not too_large:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            too_large = len(body) > limit
        if too_large:
            response = JSONResponse({"detail": "Request body is too large"}, status_code=413)
            await response(scope, receive, send)
            return

        pending = [{"type": "http.request", "body": bytes(body), "more_body": False}]

        async def replay() -> Message:
            return pending.pop() if pending else await receive()

        await self.app(scope, replay, send)


class ReadCacheMiddleware(BaseHTTPMiddleware):
    """Tiered-TTL cache for public feed/search/opportunity responses (sec 11.1).
    TTL-only for now - see core/cache.py for why version-bump invalidation
    is deferred.

    Reads and writes L1 (in-process), with L2 (Upstash) only when enabled,
    so the cache keeps serving when Upstash is out of quota or unreachable -
    the failure mode that sent every public request to Postgres on 2026-08-18."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if (
            request.method != "GET"
            or _private_request(request)
            or not _is_cacheable(request.url.path)
        ):
            return await call_next(request)

        # Next caches its own public snapshots. On regeneration it must read
        # the origin, since our L1/L2 entries may predate the write that caused
        # the invalidation. This is a public read with the same rate limits.
        if request.headers.get("X-Aspirova-Snapshot") == "1" and request.url.path != "/trust":
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        settings = get_settings()
        redis = get_redis() if settings.read_cache_l2_enabled else None
        allowed_params = _allowed_cache_query_params(request)
        key = build_cache_key(
            request.url.path,
            request.query_params.multi_items(),
            allowed_params,
        )
        # Resolved before the read so the in-process tier can be populated
        # from an L2 hit with the same TTL the route would have written.
        ttl_seconds = _cache_ttl_seconds(request.url.path)

        # Founder corrections must replace the cached detail before ISR fetches
        # it. Other routes keep their normal TTL even if this header is present.
        refresh_detail = (
            request.headers.get("X-Aspirova-Refresh") == "1"
            and request.url.path.startswith("/opportunity/")
            and len(request.url.path.split("/")) == 3
            and bool(request.url.path.rsplit("/", 1)[1])
        )
        cached = None if refresh_detail else await cache_get(redis, key, l1_ttl_seconds=ttl_seconds)
        if cached is not None:
            return Response(
                content=cached,
                media_type="application/json",
                headers={
                    "X-Cache": "HIT",
                    "Cache-Control": _cache_control_header(request.url.path),
                },
            )

        response = await call_next(request)
        varied_headers = {
            name.strip().lower() for name in response.headers.get("vary", "").split(",")
        }
        if "set-cookie" in response.headers or varied_headers.intersection(
            {"authorization", "cookie", "*"}
        ):
            response.headers["Cache-Control"] = _PRIVATE_CACHE_CONTROL
            return response
        if response.status_code != 200 or any(
            directive in response.headers.get("cache-control", "").lower()
            for directive in ("private", "no-store", "no-cache")
        ):
            return response

        body = b"".join([chunk async for chunk in response.body_iterator])
        await cache_set(redis, key, body.decode(), ttl_seconds, write_l1=True)

        headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
        headers["X-Cache"] = "MISS"
        headers["Cache-Control"] = _cache_control_header(request.url.path)
        return Response(
            content=body,
            status_code=response.status_code,
            media_type=response.media_type or "application/json",
            headers=headers,
        )


class PrivateCacheMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if _private_request(request):
            response.headers["Cache-Control"] = _PRIVATE_CACHE_CONTROL
            path = request.url.path.rstrip("/")
            if path == "/career-calendar/feed" or path.startswith("/career-calendar/feed/"):
                response.headers["X-Robots-Tag"] = "noindex, nofollow"
                response.headers["Referrer-Policy"] = "no-referrer"
            if (
                _is_cacheable(path)
                or path == "/reports"
                or path == "/career-calendar"
                or path.startswith("/career-calendar/")
            ):
                response.headers.add_vary_header("Authorization")
        return response


class TimingMiddleware(BaseHTTPMiddleware):
    """X-Total-Time-Ms / X-DB-Time-Ms on every response (Doc handoffs/
    PHASE-2-HANDOFF.md sec 3/6) - the Lever-2 migration decision needs the
    DB hop isolated from total request time, not conflated with compute or
    the rate-limit/cache checks this wraps."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        token = start_request()
        total_start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            db_ms = end_request(token)
        total_ms = (time.perf_counter() - total_start) * 1000
        response.headers["X-Total-Time-Ms"] = f"{total_ms:.2f}"
        response.headers["X-DB-Time-Ms"] = f"{db_ms:.2f}"
        return response
