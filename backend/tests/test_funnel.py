"""Funnel contract tests using a stub session and no database."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from api import funnel


@pytest.fixture()
def funnel_client():
    app = FastAPI()
    app.include_router(funnel.router)
    session = Mock()
    app.dependency_overrides[funnel.get_db] = lambda: session
    app.dependency_overrides[funnel.enforce_view_rate_limit] = lambda: None
    with TestClient(app) as client:
        yield client, session


@pytest.mark.parametrize(
    "payload",
    [
        {"event": "anything", "source": "direct"},
        {"event": "landing", "source": "raw-utm-source"},
        {"event": "signup", "source": "direct", "user_id": "private"},
        {"event": "save", "source": 5},
        {"event": "watch"},
    ],
)
def test_funnel_rejects_unknown_values_without_writing(funnel_client, payload):
    client, session = funnel_client
    assert client.post("/funnel", json=payload).status_code == 422
    session.execute.assert_not_called()


def test_funnel_limits_body_size_without_writing(funnel_client):
    client, session = funnel_client
    assert client.post("/funnel", content="x" * 129).status_code == 413
    session.execute.assert_not_called()


def test_funnel_writes_only_day_event_source_and_count_in_one_upsert(funnel_client):
    client, session = funnel_client
    response = client.post(
        "/funnel",
        content='{"event":"landing","source":"linkedin"}',
        headers={"Content-Type": "text/plain"},
    )
    assert response.status_code == 204
    session.execute.assert_called_once()
    session.commit.assert_called_once()
    statement = session.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "ON CONFLICT (day, event, source) DO UPDATE SET count" in str(statement)
    assert {name: statement.params[name] for name in ("event", "source", "count")} == {
        "event": "landing",
        "source": "linkedin",
        "count": 1,
    }


@pytest.mark.parametrize("header", ["DNT", "Sec-GPC"])
def test_funnel_skips_privacy_opt_out(funnel_client, header):
    client, session = funnel_client
    response = client.post(
        "/funnel", json={"event": "landing", "source": "referral"}, headers={header: "1"}
    )
    assert response.status_code == 204
    session.execute.assert_not_called()
