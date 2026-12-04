"""Integration tests for the authenticated in-app notification endpoints."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.auth import get_current_user
from api.deps import get_db
from api.main import app
from api.notifications import _notification_copy, _unsubscribe_detail
from core import models
from core.unsubscribe import make_token


def test_company_alert_fallback_and_unsubscribe_copy() -> None:
    title, body = _notification_copy("instant_alert", "Software Intern", None)
    assert title == "New at a company you follow"
    assert body == "We found ‘Software Intern’ at a company you follow."
    assert "company alerts" in _unsubscribe_detail("instant_alerts")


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
def seeded(db_session: Session):
    suffix = str(uuid.uuid4())
    user = models.User(email=f"notifications-user-{suffix}@example.com")
    other_user = models.User(email=f"notifications-other-user-{suffix}@example.com")
    company = models.Company(
        slug=f"notifications-company-{suffix}",
        name="Dream Company",
    )
    opportunity = models.Opportunity(
        slug=f"notifications-opportunity-{suffix}",
        company=company,
        title="Software Engineering Intern",
        apply_url="https://example.com/apply",
    )
    db_session.add_all([user, other_user, company, opportunity])
    db_session.flush()

    sent_at = datetime.now(timezone.utc)
    notifications = [
        models.Notification(
            user_id=user.id,
            type="closing_soon",
            opportunity_id=opportunity.id,
            status="sent",
            sent_at=sent_at,
        ),
        models.Notification(
            user_id=user.id,
            type="instant_alert",
            opportunity_id=opportunity.id,
            status="sent",
            sent_at=sent_at + timedelta(seconds=1),
        ),
        models.Notification(
            user_id=user.id,
            type="daily_digest",
            status="sent",
            sent_at=sent_at + timedelta(seconds=2),
        ),
        models.Notification(
            user_id=user.id,
            type="weekly_report",
            status="sent",
            sent_at=sent_at + timedelta(seconds=3),
        ),
        models.Notification(
            user_id=user.id,
            type="instant_alert",
            opportunity_id=opportunity.id,
            status="failed",
        ),
        models.Notification(
            user_id=other_user.id,
            type="instant_alert",
            opportunity_id=opportunity.id,
            status="sent",
            sent_at=sent_at + timedelta(seconds=4),
        ),
    ]
    db_session.add_all(notifications)
    db_session.flush()
    return {
        "user": user,
        "other_user": other_user,
        "notifications": notifications,
        "opportunity": opportunity,
    }


@pytest.fixture
def client(db_session: Session, seeded):
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: seeded["user"]
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_list_notifications_returns_delivered_alerts_with_client_ready_copy(client, seeded) -> None:
    response = client.get("/notifications")

    assert response.status_code == 200
    payload = response.json()
    assert payload["unread"] == 4
    assert len(payload["items"]) == 4
    assert all(item["read"] is False for item in payload["items"])
    assert all(item["id"] != seeded["notifications"][-1].id for item in payload["items"])

    items_by_type = {item["type"]: item for item in payload["items"]}
    closing_soon = items_by_type["closing_soon"]
    assert closing_soon["id"] == seeded["notifications"][0].id
    assert closing_soon["title"] == "Closing soon"
    assert closing_soon["body"] == "‘Software Engineering Intern’ closes soon — don’t miss it."
    assert closing_soon["opportunity_slug"] == seeded["opportunity"].slug
    assert closing_soon["opportunity_title"] == "Software Engineering Intern"
    assert closing_soon["company_name"] == "Dream Company"
    assert closing_soon["created_at"]
    assert items_by_type["instant_alert"]["title"] == "New at a company you follow"
    assert (
        items_by_type["instant_alert"]["body"]
        == "We found ‘Software Engineering Intern’ at Dream Company."
    )
    assert items_by_type["daily_digest"]["title"] == "Your daily digest"
    assert (
        items_by_type["daily_digest"]["body"] == "New opportunities matched your interests today."
    )
    assert items_by_type["weekly_report"]["title"] == "Your weekly career report"
    assert items_by_type["weekly_report"]["body"] == "Your week in opportunities is ready."


def test_unread_count_and_mark_all_read_are_scoped_to_current_user(
    client, db_session, seeded
) -> None:
    response = client.get("/notifications/unread-count")
    assert response.status_code == 200
    assert response.json() == {"unread": 4}

    marked = client.post("/notifications/read")
    assert marked.status_code == 200
    assert marked.json() == {"unread": 0, "changed": 5}
    assert client.get("/notifications/unread-count").json() == {"unread": 0}

    user_notifications = list(
        db_session.scalars(
            select(models.Notification).where(models.Notification.user_id == seeded["user"].id)
        )
    )
    assert all(notification.read_at is not None for notification in user_notifications)

    other_notification = seeded["notifications"][-1]
    assert other_notification.read_at is None


def test_cursor_walks_all_rows_in_timestamp_and_id_order(client, db_session, seeded) -> None:
    sent_at = datetime(2026, 11, 25, tzinfo=timezone.utc)
    notices = [
        models.Notification(
            user_id=seeded["user"].id,
            type="subscription_activated",
            status="sent",
            sent_at=sent_at + timedelta(seconds=i // 40) if i < 95 else None,
        )
        for i in range(120)
    ]
    db_session.add_all(notices)
    db_session.flush()
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    expected = sorted(notices, key=lambda n: (n.sent_at or oldest, n.id), reverse=True)

    params = {"category": "subscription_activated", "limit": 24}
    seen = []
    for _ in range(5):
        response = client.get("/notifications", params=params)
        assert response.status_code == 200
        page = response.json()
        assert len(page["items"]) == 24
        seen.extend(item["id"] for item in page["items"])
        if page["next_cursor"] is None:
            break
        params["before"] = page["next_cursor"]

    assert page["next_cursor"] is None
    assert seen == [notice.id for notice in expected]
    assert client.get("/notifications", params={"before": "broken"}).status_code == 422


def test_mark_selected_and_unread_filter_are_scoped(client, db_session, seeded) -> None:
    selected, untouched, _, _, _, other = seeded["notifications"]
    payload = {"ids": [selected.id, selected.id, other.id]}
    response = client.post("/notifications/read", json=payload)
    assert response.status_code == 200
    assert response.json() == {"unread": 3, "changed": 1}
    assert client.post("/notifications/read", json=payload).json() == {"unread": 3, "changed": 0}
    assert client.post("/notifications/read", json={"ids": []}).json() == {
        "unread": 3,
        "changed": 0,
    }
    assert client.post("/notifications/read", json={"ids": [selected.id] * 101}).status_code == 422

    unread = client.get("/notifications", params={"unread_only": "true"}).json()
    assert unread["unread"] == 3
    assert len(unread["items"]) == 3
    assert all(not item["read"] for item in unread["items"])
    assert selected.id not in {item["id"] for item in unread["items"]}
    assert unread["next_cursor"] is None
    all_items = client.get("/notifications").json()["items"]
    assert next(item for item in all_items if item["id"] == selected.id)["read"]
    db_session.refresh(untouched)
    db_session.refresh(other)
    assert untouched.read_at is None
    assert other.read_at is None


def test_empty_object_marks_all(client) -> None:
    assert client.post("/notifications/read", json={}).json() == {"unread": 0, "changed": 5}


def test_other_users_notifications_are_not_visible(client, seeded) -> None:
    response = client.get("/notifications")

    assert response.status_code == 200
    returned_ids = {item["id"] for item in response.json()["items"]}
    assert seeded["notifications"][-1].id not in returned_ids


def test_invalid_unsubscribe_post_is_honest_and_does_not_write(client, db_session, seeded) -> None:
    user = seeded["user"]
    user.notification_prefs = {"daily_digest": True}
    db_session.flush()

    response = client.post(
        "/notifications/unsubscribe",
        params={"token": "forged.deadbeef"},
    )
    db_session.refresh(user)

    assert response.status_code == 200
    assert "didn't work" in response.text
    assert "Open email settings" in response.text
    assert user.notification_prefs == {"daily_digest": True}


def test_valid_unsubscribe_post_names_list_and_preserves_other_preferences(
    client, db_session, seeded, monkeypatch
) -> None:
    monkeypatch.setattr(
        "core.unsubscribe._signing_key", lambda: b"pinned-test-key-do-not-use-in-prod"
    )
    user = seeded["user"]
    user.notification_prefs = {"daily_digest": True, "weekly_report": False}
    db_session.flush()
    token = make_token(user.id, "hackathon_digest")

    response = client.post(
        "/notifications/unsubscribe",
        params={"token": token},
    )
    db_session.refresh(user)

    assert response.status_code == 200
    assert "hackathon digest" in response.text
    assert user.notification_prefs == {
        "daily_digest": True,
        "weekly_report": False,
        "hackathon_digest": False,
    }


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/notifications"),
        ("get", "/notifications/unread-count"),
        ("post", "/notifications/read"),
    ],
)
def test_notification_endpoints_require_authentication(method: str, path: str) -> None:
    client = TestClient(app)

    response = getattr(client, method)(path)

    assert response.status_code == 401


def test_saved_warning_and_unsubscribe_copy() -> None:
    title, body = _notification_copy(
        "saved_safety", "Internship", None, {"safety": {"kind": "recalled"}}
    )
    assert title == "Safety warning"
    assert body == "‘Internship’ was withdrawn. Don't pay fees or share documents."
    assert _unsubscribe_detail("closing_soon") == (
        "You won't get updates about your saved opportunities (deadline reminders, "
        "closures and safety warnings) by email any more. In-app warnings stay on. "
        "You can turn them back on in your account settings."
    )
