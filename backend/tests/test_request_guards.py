"""Who a request is counted as, what is limited by default, and how large it may be."""

import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.exc import DataError
from starlette.requests import Request as StarletteRequest

from api import middleware
from api.main import app, settings, unstorable_value

WORKER = "2a06:98c0:3600::103"
client = TestClient(app)


def _request(**headers: str) -> StarletteRequest:
    raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    scope = {"type": "http", "method": "GET", "path": "/", "headers": raw}
    return StarletteRequest({**scope, "client": ("10.0.0.7", 1234)})


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        # Cloudflare's own header decides; what the caller forwarded does not matter.
        (
            {"cf_connecting_ip": "203.0.113.5", "x_forwarded_for": "198.51.100.1, 203.0.113.5"},
            "203.0.113.5",
        ),
        ({"x_forwarded_for": "198.51.100.1, 10.0.0.1"}, "198.51.100.1"),
        # Text that is not an address never becomes a key of its own.
        ({"x_forwarded_for": "not-an-address"}, "10.0.0.7"),
        ({"cf_connecting_ip": "junk", "x_forwarded_for": "198.51.100.1"}, "198.51.100.1"),
        ({}, "10.0.0.7"),
        # One IPv6 connection is one visitor, whichever of its addresses it uses.
        ({"cf_connecting_ip": "2001:db8:1:2::1"}, "2001:db8:1:2::/64"),
        ({"cf_connecting_ip": "2001:db8:1:2:ffff::9"}, "2001:db8:1:2::/64"),
        ({"cf_connecting_ip": "2001:db8:1:3::1"}, "2001:db8:1:3::/64"),
        ({"cf_connecting_ip": "::ffff:203.0.113.5"}, "203.0.113.5"),
    ],
)
def test_client_ip(headers, expected) -> None:
    assert middleware.client_ip(_request(**headers)) == expected


def test_changing_forwarded_for_does_not_reset_a_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_csp_report_per_minute", 2)

    def report(forwarded: str) -> int:
        headers = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": forwarded}
        return client.post("/csp-report", content="x", headers=headers).status_code

    assert [report(f"198.51.100.{n}") for n in range(4)] == [415, 415, 429, 429]


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/account/me"), ("POST", "/referral/claim"), ("GET", "/no-such-route")],
)
def test_routes_without_their_own_bucket_share_a_default_limit(monkeypatch, method, path) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_default_per_minute", 2)
    statuses = [client.request(method, path).status_code for _ in range(3)]
    assert 429 not in statuses[:2]
    assert statuses[2] == 429


def test_health_is_never_limited(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_default_per_minute", 1)
    assert {client.get("/health").status_code for _ in range(4)} == {200}


def test_own_site_pages_do_not_share_a_visitor_bucket(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_default_per_minute", 1)
    monkeypatch.setattr(settings, "rate_limit_own_site_per_minute", 3)
    own = {"CF-Connecting-IP": WORKER, "CF-Worker": "aspirova.org"}
    other_worker = {"CF-Connecting-IP": WORKER, "CF-Worker": "elsewhere.example"}
    visitor = {"CF-Connecting-IP": "203.0.113.20", "CF-Worker": "aspirova.org"}

    def statuses(headers: dict[str, str], count: int) -> list[int]:
        return [client.get("/no-such-route", headers=headers).status_code for _ in range(count)]

    assert statuses(own, 4) == [404, 404, 404, 429]
    # Naming our zone from any other address, or being another Worker, earns nothing.
    assert statuses(visitor, 2) == [404, 429]
    assert statuses(other_worker, 2) == [404, 429]


def _echo_app() -> TestClient:
    echo = FastAPI()
    echo.add_middleware(middleware.ReadCacheMiddleware)
    echo.add_middleware(middleware.BodyLimitMiddleware)
    echo.add_middleware(middleware.RateLimitMiddleware)

    class Body(BaseModel):
        text: str

    @echo.post("/json")
    def read_json(body: Body) -> int:
        return len(body.text)

    @echo.post("/raw")
    async def read_raw(request: Request) -> int:
        return len(await request.body())

    return TestClient(echo)


@pytest.mark.parametrize("path", ["/json", "/raw"])
@pytest.mark.parametrize("streamed", [False, True], ids=["declared", "chunked"])
def test_oversized_bodies_are_refused(monkeypatch, path, streamed) -> None:
    monkeypatch.setattr(settings, "max_request_body_bytes", 1_000)
    echo = _echo_app()

    def post(length: int) -> int:
        body = b'{"text":"' + b"a" * (length - 11) + b'"}'
        content = iter([body[:600], body[600:]]) if streamed else body
        headers = {"Content-Type": "application/json"}
        return echo.post(path, content=content, headers=headers).status_code

    assert post(1_000) == 200
    assert post(1_001) == 413


def test_every_response_carries_the_security_headers() -> None:
    for response in (client.get("/health"), client.get("/no-such-route")):
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert response.headers["Strict-Transport-Security"].startswith("max-age=")


@pytest.mark.parametrize(
    "path",
    [
        "/search?q=%00",
        "/opportunity/%00",
        "/programme/a%00b",
        "/for-you?skills=%00",
        "/feed?top=99999999999999999999",
        "/search?q=engineer&min_stipend=9223372036854775808",
        "/search?q=engineer&campus=%00",
    ],
)
def test_values_the_database_cannot_hold_are_refused(path) -> None:
    response = TestClient(app, raise_server_exceptions=False).get(path)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)


def test_a_data_error_of_our_own_is_still_an_error() -> None:
    class Overlong(Exception):
        sqlstate = "22001"

    error = DataError("INSERT", {}, Overlong())
    with pytest.raises(DataError):
        asyncio.run(unstorable_value(_request(), error))


@pytest.mark.parametrize(
    "body", [b'{"email": 1e999}', b'"\\ud800"', b'{"email": {"secret-looking": "\\ud800"}}']
)
def test_a_refused_body_is_explained_without_being_repeated(body) -> None:
    response = TestClient(app, raise_server_exceptions=False).post(
        "/waitlist", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert {frozenset(error) for error in response.json()["detail"]} == {
        frozenset({"type", "loc", "msg"})
    }
    assert "secret-looking" not in response.text
