import inspect

import pytest
from fastapi.testclient import TestClient

from api.main import app, health, settings

client = TestClient(app)


def test_health(monkeypatch) -> None:
    monkeypatch.setattr("api.main.key_fingerprint", lambda: "0123456789ab")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["unsubscribe_key"] == "0123456789ab"


def test_health_never_waits_for_a_worker_thread() -> None:
    """Render restarts the instance when /health misses its 5 s check (2026-11-10).

    A sync handler queues for the same thread pool that a burst of requests fills
    while each waits for a DB connection, so /health must stay a coroutine with no I/O.
    """
    assert inspect.iscoroutinefunction(health)


@pytest.mark.parametrize(
    ("render_sha", "fallback_sha", "expected"),
    [
        ("render-sha", "fallback-sha", "render-sha"),
        ("", "fallback-sha", "fallback-sha"),
        ("", "", "dev"),
    ],
)
def test_release_header(monkeypatch, render_sha, fallback_sha, expected) -> None:
    monkeypatch.setenv("RENDER_GIT_COMMIT", render_sha)
    monkeypatch.setenv("ASPIROVA_RELEASE_SHA", fallback_sha)
    monkeypatch.setattr("api.main.key_fingerprint", lambda: "0123456789ab")
    origin = {"Origin": settings.cors_origins_list[0]}

    response = client.get("/health", headers=origin)
    assert response.status_code == 200
    assert response.headers["X-Aspirova-Release"] == expected
    assert response.headers["Access-Control-Expose-Headers"] == "X-Aspirova-Release"

    response = client.options("/health", headers={**origin, "Access-Control-Request-Method": "GET"})
    assert response.status_code == 200
    assert response.headers["X-Aspirova-Release"] == expected

    response = client.get("/missing")
    assert response.status_code == 404
    assert response.headers["X-Aspirova-Release"] == expected


def test_release_header_on_unhandled_error(monkeypatch) -> None:
    def fail() -> str:
        raise RuntimeError("test error")

    monkeypatch.setenv("RENDER_GIT_COMMIT", "render-sha")
    monkeypatch.setattr("api.main.key_fingerprint", fail)
    response = TestClient(app, raise_server_exceptions=False).get("/health")
    assert response.status_code == 500
    assert response.headers["X-Aspirova-Release"] == "render-sha"
