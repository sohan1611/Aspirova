"""Waitlist input, founder notification and daily capacity."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from api import waitlist
from api.deps import get_db
from api.main import app
from core import email_outbox, founder_mail

client = TestClient(app)


@pytest.fixture(autouse=True)
def db_session(engine, monkeypatch):
    monkeypatch.setattr(waitlist.get_settings(), "waitlist_notify_email", "")
    monkeypatch.setattr(waitlist, "get_redis", lambda: None)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection) as session:
            app.dependency_overrides[get_db] = lambda: session
            try:
                yield session
            finally:
                app.dependency_overrides.pop(get_db, None)
        transaction.rollback()


def test_waitlist_bounds_email_length():
    email = "a" * 242 + "@example.com"
    assert client.post("/waitlist", json={"email": email}).status_code == 200
    assert client.post("/waitlist", json={"email": "a" + email}).status_code == 422


def test_waitlist_capacity_is_per_utc_day_and_accepts_repeats(db_session, monkeypatch):
    now = datetime(2100, 1, 2, 12, tzinfo=UTC)
    midnight = now.replace(hour=0)
    founder = "founder@example.test"
    monkeypatch.setattr(founder_mail, "utcnow", lambda: now)
    monkeypatch.setattr(waitlist.get_settings(), "waitlist_notify_email", founder)
    calls = []

    def queue(identity, *, kind="waitlist", created_at=midnight):
        email_outbox.enqueue(
            db_session, to=founder, kind=kind, identity=identity, payload={}, now=created_at
        )

    def fake_send(*, session, identity, **kwargs):
        assert session is db_session
        calls.append(identity)
        queue(identity)
        return True

    monkeypatch.setattr(waitlist, "send_email", fake_send)
    queue("previous@example.test", created_at=midnight - timedelta(seconds=1))
    queue("report", kind="report_intake")
    for index in range(9):
        queue(f"reader{index}@example.test")

    assert client.post("/waitlist", json={"email": "Last@example.test"}).status_code == 200
    repeat = client.post("/waitlist", json={"email": "LAST@example.test"})
    assert repeat.status_code == 200 and repeat.json() == {"ok": True}
    for address in ("next@example.test", "previous@example.test"):
        response = client.post("/waitlist", json={"email": address})
        assert response.status_code == 503
        assert "try again tomorrow" in response.json()["detail"]
    assert calls == ["last@example.test"]


def test_invalid_email_returns_422() -> None:
    response = client.post("/waitlist", json={"email": "not-an-email"})
    assert response.status_code == 422


def test_valid_email_returns_ok() -> None:
    response = client.post("/waitlist", json={"email": "waitlist-test@example.com"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_signup_email_is_html_escaped_in_notification(monkeypatch) -> None:
    email = "<b>&\"'</b>@x.co"
    sent_emails: list[dict[str, str]] = []

    def fake_send(*, to: str, subject: str, html: str, text: str, **kwargs) -> bool:
        sent_emails.append({"to": to, "subject": subject, "html": html, "text": text})
        return True

    monkeypatch.setattr(waitlist.get_settings(), "waitlist_notify_email", "founder@example.com")
    monkeypatch.setattr(waitlist, "get_redis", lambda: None)
    monkeypatch.setattr(waitlist, "send_email", fake_send)

    response = client.post("/waitlist", json={"email": email})

    assert response.status_code == 200
    assert len(sent_emails) == 1
    assert sent_emails[0]["html"] == (
        "<p>New waitlist signup: &lt;b&gt;&amp;&quot;&#x27;&lt;/b&gt;@x.co</p>"
    )
    assert "<b>" not in sent_emails[0]["html"]
    assert sent_emails[0]["text"] == f"New waitlist signup: {email}"
