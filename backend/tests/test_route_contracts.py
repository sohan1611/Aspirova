"""Guard the sign-in boundary and exercise malformed input through the whole API."""

import json
import socket
import sys
from collections import defaultdict
from urllib.parse import quote, urlencode

import httpx
import pytest
from fastapi import Depends
from fastapi.openapi.utils import get_openapi
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from api import for_you, funnel, reports
from api.auth import get_current_user
from api.delivery import require_admin
from api.deps import get_db
from api.main import app
from core import models
from core.config import get_settings
from core.ratelimit import RateLimitResult
from tests.test_account import db_session as db_session, free_plan as free_plan, user as user

# No user session required. Admin, webhook and signed-link checks are separate.
PUBLIC_ROUTES = {
    "GET /admin/delivery",
    "GET /admin/delivery/view",
    "GET /calendar",
    "GET /calendar/coverage",
    "GET /career-calendar/feed/{token}.ics",
    "GET /career-calendar/feed/{token:path}",
    "GET /companies",
    "GET /companies/external",
    "GET /companies/search",
    "GET /companies/top",
    "GET /company/{slug}",
    "GET /delivery-health",
    "GET /digest/sample",
    "GET /email-samples/{kind}",
    "GET /facets",
    "GET /feed",
    "GET /for-you",
    "GET /health",
    "GET /notifications/keep-digest",
    "GET /notifications/unsubscribe",
    "GET /opportunity/{slug}",
    "GET /opportunity/{slug}/similar",
    "GET /plans",
    "GET /programme/{slug}",
    "GET /programme/{slug}/preparation",
    "GET /programmes",
    "GET /reports/status/{reference}",
    "GET /search",
    "GET /search/related",
    "GET /sitemap-companies",
    "GET /sitemap-opportunities",
    "GET /sitemap-opportunities/count",
    "GET /stats",
    "GET /trending",
    "GET /trust",
    "POST /csp-report",
    "POST /email/webhook",
    "POST /funnel",
    "POST /notifications/keep-digest",
    "POST /notifications/unsubscribe",
    "POST /opportunities/{slug}/actions/{action}",
    "POST /opportunities/{slug}/view",
    "POST /payments/webhook",
    "POST /reports",
    "POST /waitlist",
}


def _dependencies(dependant):
    for child in dependant.dependencies:
        yield child.call
        yield from _dependencies(child)


def _routes(routes):
    for route in routes:
        if hasattr(route, "dependant"):
            dependencies = set(_dependencies(route.dependant))
            for method in sorted(route.methods):
                yield method, route, dependencies
        elif hasattr(route, "original_router"):
            yield from _routes(route.original_router.routes)
        elif hasattr(route, "routes"):
            yield from _routes(route.routes)


def test_public_routes_are_listed():
    public = set()
    for method, route, dependencies in _routes(app.routes):
        name = f"{method} {route.path}"
        if route.path == "/admin" or route.path.startswith("/admin/"):
            assert require_admin in dependencies, f"{name} must depend on require_admin"
        if get_current_user not in dependencies:
            public.add(name)
    assert public == PUBLIC_ROUTES, (
        f"Add sign-in or deliberately list these in PUBLIC_ROUTES: {sorted(public - PUBLIC_ROUTES)}. "
        f"Remove stale entries: {sorted(PUBLIC_ROUTES - public)}"
    )


@pytest.fixture
def client(db_session, monkeypatch):
    async def allow(*args, **kwargs):
        return RateLimitResult(allowed=True)

    # Patch the references imported by both middleware and route dependencies.
    for name, module in tuple(sys.modules.items()):
        if name.startswith("api."):
            if hasattr(module, "check_rate_limit"):
                monkeypatch.setattr(module, "check_rate_limit", allow)
            if hasattr(module, "get_redis"):
                monkeypatch.setattr(module, "get_redis", lambda: None)

    def unexpected_network(*args, **kwargs):
        pytest.fail("Route contracts must not contact outside services")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected_network)
    monkeypatch.setattr("razorpay.Client", unexpected_network)
    monkeypatch.setattr("resend.Emails.send", unexpected_network)
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_features_enabled", False)
    monkeypatch.setattr(settings, "waitlist_notify_email", "")
    # Unconfigured webhooks and admin endpoints would return a setup 503.
    for key in (
        "delivery_admin_token",
        "resend_webhook_secret",
        "razorpay_webhook_secret",
        "unsubscribe_secret",
    ):
        monkeypatch.setattr(settings, key, "route-test-only")

    connection = db_session.connection()

    def request_db():
        # Neither an endpoint's commit nor a failed SQL statement should affect
        # the next case. The outer transaction belongs to the account fixture.
        savepoint = connection.begin_nested()
        try:
            with Session(bind=connection, join_transaction_mode="rollback_only") as db:
                yield db
        finally:
            if savepoint.is_active:
                savepoint.rollback()

    monkeypatch.setitem(app.dependency_overrides, get_db, request_db)
    # Reuse one event loop for the entire matrix.
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as http:
        yield http


_VALID = {
    "q": "engineer",
    "year": "2026",
    "from": "2026-01-01",
    "to": "2026-01-07",
    "slug": "example",
    "action": "apply",
}


def _url(path, query, **overrides):
    # Encode malformed UTF-8 as wire bytes instead of failing in the test client.
    values = defaultdict(lambda: "1", _VALID)
    for key, value in overrides.items():
        values[key] = quote(str(value), safe="", errors="surrogatepass")
    url = path.format_map(values)
    return url + "?" + urlencode(query, errors="surrogatepass") if query else url


def test_signed_out_requests_are_refused(client):
    for method, route, dependencies in _routes(app.routes):
        if get_current_user in dependencies:
            response = client.request(method, _url(route.path_format, {}))
            status = response.status_code
            assert status in {401, 403}, f"{method} {route.path}: {status}"


_BAD = ("\x00", "\ud800", 10**30, -1, "x" * 4096)
_BAD_JSON = (*_BAD, None, [None], {"stream": "\x00"})
_REQUIRED = {
    "email": "a@example.test",
    "params": {"q": "engineer"},
    "company_slugs": ["example"],
    "roles": [],
    "event": "landing",
    "source": "direct",
}


def _object_schema(schema, schemas):
    if "$ref" in schema:
        return schemas[schema["$ref"].split("/")[-1]]
    for option in schema.get("anyOf", []):
        if obj := _object_schema(option, schemas):
            return obj
    return schema if "properties" in schema else {}


def _required_body(schema):
    return {name: _REQUIRED.get(name, "bug") for name in schema.get("required", [])}


def _body_cases(schema, schemas):
    # Supply valid siblings, including when probing nested saved-search filters.
    base = _required_body(schema)
    for name, field in schema.get("properties", {}).items():
        for value in _BAD_JSON:
            yield f"{name}={repr(value)[:24]}", {**base, name: value}
        nested = _object_schema(field, schemas)
        for case, body in _body_cases(nested, schemas):
            yield f"{name}.{case}", {**base, name: body}


def _cases(path, operation, schemas):
    params = operation.get("parameters", [])
    query = {
        p["name"]: _VALID.get(p["name"], "1")
        for p in params
        if p["in"] == "query" and p.get("required")
    }
    content = operation.get("requestBody", {}).get("content", {})
    schema = _object_schema(content.get("application/json", {}).get("schema", {}), schemas)
    if path == "/funnel":  # Parsed directly from the request stream.
        schema = funnel.FunnelEvent.model_json_schema()
    body = json.dumps(_required_body(schema)).encode() if schema else None
    url = _url(path, query)
    for param in params:
        location, name = param["in"], param["name"]
        if location not in {"query", "path"}:
            continue
        for value in _BAD:
            if location == "path":
                target = _url(path, query, **{name: value})
            else:
                target = _url(path, {**query, name: value})
            yield f"{location}.{name}={repr(value)[:24]}", target, body
    for case, payload in _body_cases(schema, schemas):
        # JSON escapes can represent a lone surrogate, unlike UTF-8 text.
        yield f"body.{case}", url, json.dumps(payload).encode()
    # Include fieldless routes, hidden HTML pages and raw-body handlers too.
    yield "malformed JSON", url, b"{"


def test_malformed_input_never_causes_a_server_error(client, user, monkeypatch):
    def current(db: Session = Depends(get_db)):
        return db.get(models.User, user.id)

    for dependency in (get_current_user, for_you.for_you_reader, reports.get_optional_current_user):
        monkeypatch.setitem(app.dependency_overrides, dependency, current)
    # The middleware also needs to see a signed-in request to bypass public caches.
    client.headers["Authorization"] = "Bearer test-user"
    spec = get_openapi(title=app.title, version=app.version, routes=app.routes)
    for method, route, _ in _routes(app.routes):
        path = route.path_format
        if (method, path) == ("POST", "/account/delete"):
            continue
        operation = spec["paths"][path][method.lower()] if route.include_in_schema else {}
        media = "application/csp-report" if path == "/csp-report" else "application/json"
        for case, url, body in _cases(path, operation, spec["components"]["schemas"]):
            response = client.request(method, url, content=body, headers={"Content-Type": media})
            if response.status_code == 503 and path in {"/copilot", "/resume", "/resume/matches"}:
                assert response.json() == {"detail": "feature_unavailable"}
                continue
            assert response.status_code < 500, f"{method} {path} {case}: {response.status_code}"
