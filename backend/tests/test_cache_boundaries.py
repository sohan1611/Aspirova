from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from api import bookmarks, delivery, middleware
from api.auth import get_current_user
from api.deps import get_db


@pytest.fixture
def cache_client(monkeypatch):
    settings = SimpleNamespace(read_cache_l2_enabled=False, read_cache_ttl_seconds=120)
    monkeypatch.setattr(middleware, "get_settings", lambda: settings)
    cache_get = AsyncMock(return_value='{"source":"cache"}')
    cache_set = AsyncMock()
    monkeypatch.setattr(middleware, "cache_get", cache_get)
    monkeypatch.setattr(middleware, "cache_set", cache_set)
    # This app's /feed takes no parameters. Remembering that for the real /feed
    # would make every later test share one cached answer.
    monkeypatch.setattr(middleware, "_ROUTE_QUERY_PARAM_CACHE", {})
    app = FastAPI()
    app.add_middleware(middleware.ReadCacheMiddleware)
    app.add_middleware(middleware.PrivateCacheMiddleware)

    @app.get("/feed")
    def feed():
        return {"source": "origin"}

    @app.get("/feed/cookie")
    def cookie_response():
        return JSONResponse({"source": "origin"}, headers={"Vary": "Cookie"})

    app.include_router(bookmarks.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1)
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(
        execute=lambda _: SimpleNamespace(all=lambda: [])
    )
    return TestClient(app), cache_get, cache_set


def test_user_route_is_private(cache_client):
    client, cache_get, cache_set = cache_client
    response = client.get("/bookmarks", headers={"Authorization": "Bearer test-user"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert client.get("/bookmarks").headers["Cache-Control"] == "private, no-store"
    cache_get.assert_not_awaited()
    cache_set.assert_not_awaited()


def test_authorization_header_bypasses_shared_reads_and_writes(cache_client):
    client, cache_get, cache_set = cache_client
    for authorization in ("Bearer test-user", ""):
        response = client.get("/feed", headers={"Authorization": authorization})
        assert response.json() == {"source": "origin"}
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.headers["Vary"] == "Authorization"
    cache_get.assert_not_awaited()
    cache_set.assert_not_awaited()


def test_anonymous_cache_still_works_and_isr_reads_origin(cache_client):
    client, cache_get, cache_set = cache_client
    response = client.get("/feed")
    assert response.json() == {"source": "cache"}
    assert response.headers["Cache-Control"].startswith("public, ")
    assert "vary" not in response.headers
    origin = client.get("/feed", headers={"X-Aspirova-Snapshot": "1"})
    assert origin.json() == {"source": "origin"}
    assert origin.headers["Cache-Control"] == "no-store"
    cache_get.assert_awaited_once()
    cache_set.assert_not_awaited()

    cache_get.return_value = None
    response = client.get("/feed")
    assert response.headers["X-Cache"] == "MISS"
    assert response.headers["Cache-Control"].startswith("public, ")
    cache_set.assert_awaited_once()


def test_a_personalized_response_is_not_stored(cache_client):
    client, cache_get, cache_set = cache_client
    cache_get.return_value = None
    response = client.get("/feed/cookie")
    assert response.status_code == 200
    assert response.headers["Vary"] == "Cookie"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert "x-cache" not in response.headers
    cache_set.assert_not_awaited()


@pytest.mark.parametrize("route", ["/admin/delivery", "/admin/delivery/view"])
def test_admin_endpoints_reject_wrong_secret_without_db(monkeypatch, route):
    app = FastAPI()
    app.add_middleware(middleware.PrivateCacheMiddleware)
    app.include_router(delivery.router)
    monkeypatch.setattr(
        delivery, "get_settings", lambda: SimpleNamespace(delivery_admin_token="admin-test")
    )
    app.dependency_overrides[delivery.get_db] = lambda: pytest.fail("admin auth must run first")
    response = TestClient(app).get(route, headers={"Authorization": "Bearer wrong-test"})
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "private, no-store"
