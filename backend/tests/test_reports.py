"""Integration tests for the signed-out-friendly bug-report endpoint."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from api import reports
from api.deps import get_db
from api.main import app
from core import email_outbox, founder_mail, models


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def client(db_session: Session):
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


def _report_for_message(db_session: Session, message: str) -> models.BugReport | None:
    return db_session.scalar(select(models.BugReport).where(models.BugReport.message == message))


def test_daily_mail_limit_preserves_report_and_reference(client, db_session, monkeypatch, caplog):
    founder = "founder@example.test"
    now = datetime(2100, 1, 2, 12, tzinfo=UTC)
    monkeypatch.setattr(founder_mail, "utcnow", lambda: now)
    monkeypatch.setattr(reports.get_settings(), "waitlist_notify_email", founder)
    calls = []
    monkeypatch.setattr(reports, "send_email", lambda **kwargs: calls.append(kwargs) or True)
    for index in range(10):
        email_outbox.enqueue(
            db_session, to=founder, kind="report_intake", identity=index, payload={}, now=now
        )
    message = f"Report at daily capacity {uuid.uuid4()}"
    with caplog.at_level("WARNING", logger="api.reports"):
        response = client.post("/reports", json={"category": "bug", "message": message})

    report = _report_for_message(db_session, message)
    assert report is not None
    assert response.status_code == 200
    assert response.json() == {"ok": True, "reference": report.reference}
    assert calls == []
    warnings = [r.message for r in caplog.records if r.name == "api.reports"]
    assert len(warnings) == 1 and str(report.id) in warnings[0]


@pytest.mark.parametrize(
    "field,maximum",
    [
        ("category", 40),
        ("message", 4_000),
        ("opportunity_slug", 300),
        ("page_url", 2_000),
        ("contact_email", 254),
    ],
)
def test_report_schema_bounds_text_fields(client, field, maximum):
    body = {"category": "bug", "message": "Example"}
    body[field] = "x" * (maximum + 1)
    response = client.post("/reports", json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    if field == "message":
        body["message"] = "x" * maximum
        response = client.post("/reports", json=body)
        assert response.status_code == 422
        assert response.json()["detail"] == "Report message must be at most 2000 characters"


def test_valid_report_is_stored_and_returns_ok(client, db_session, monkeypatch) -> None:
    monkeypatch.setattr(reports.get_settings(), "waitlist_notify_email", "")
    message = f"The link redirects to an expired listing ({uuid.uuid4()})."

    response = client.post(
        "/reports",
        json={"category": "dead_link", "message": message, "page_url": "https://example.com"},
        headers={"X-Forwarded-For": "198.51.100.41"},
    )

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["reference"].startswith("R-")
    report = _report_for_message(db_session, message)
    assert report is not None
    assert report.category == "dead_link"
    assert report.message == message
    assert report.opportunity_id is None


def test_unknown_opportunity_slug_stores_an_unlinked_report(
    client, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(reports.get_settings(), "waitlist_notify_email", "")
    message = f"Unknown opportunity slug test ({uuid.uuid4()})."

    response = client.post(
        "/reports",
        json={
            "category": "wrong_info",
            "message": message,
            "opportunity_slug": f"missing-{uuid.uuid4()}",
        },
        headers={"X-Forwarded-For": "198.51.100.42"},
    )

    assert response.status_code == 200
    report = _report_for_message(db_session, message)
    assert report is not None
    assert report.opportunity_id is None


def test_invalid_category_returns_422(client) -> None:
    response = client.post(
        "/reports",
        json={"category": "not-a-category", "message": "This should be rejected."},
        headers={"X-Forwarded-For": "198.51.100.43"},
    )

    assert response.status_code == 422


def test_blank_message_returns_422(client) -> None:
    response = client.post(
        "/reports",
        json={"category": "bug", "message": "   "},
        headers={"X-Forwarded-For": "198.51.100.44"},
    )

    assert response.status_code == 422


def test_known_opportunity_slug_links_the_report(client, db_session, monkeypatch) -> None:
    monkeypatch.setattr(reports.get_settings(), "waitlist_notify_email", "")
    suffix = uuid.uuid4()
    opportunity = models.Opportunity(
        slug=f"report-opportunity-{suffix}",
        title="Reportable opportunity",
        apply_url="https://example.com/apply",
    )
    db_session.add(opportunity)
    db_session.flush()
    message = f"The deadline is wrong ({suffix})."

    response = client.post(
        "/reports",
        json={
            "category": "wrong_info",
            "message": message,
            "opportunity_slug": opportunity.slug,
        },
        headers={"X-Forwarded-For": "198.51.100.45"},
    )

    assert response.status_code == 200
    report = _report_for_message(db_session, message)
    assert report is not None
    assert report.opportunity_id == opportunity.id
