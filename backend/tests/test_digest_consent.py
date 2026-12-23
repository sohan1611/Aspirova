"""Readers must agree to the digest (core/digest_consent.py).

An account from before the question keeps its digest for 30 days and sees a "Keep
sending me this" button. A newer account gets nothing until it says yes. Only people
who said yes may be sent through Cloudflare.
"""

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pipeline.notifications as notifications
from api.auth import get_current_user
from api.deps import get_db
from api.main import app
from core import digest_consent, email_outbox, models
from core.config import get_settings
from core.email_templates import email_layout
from core.unsubscribe import make_token, signed_url

ASK_FROM = datetime(2031, 4, 1, tzinfo=UTC)
OLD, NEW = ASK_FROM - timedelta(seconds=1), ASK_FROM
LAST = ASK_FROM + timedelta(days=30) - timedelta(seconds=1)
KEEP = digest_consent.KEEP_TOKEN_KEY


@pytest.fixture(autouse=True)
def _dates_and_signing(monkeypatch):
    monkeypatch.setattr(digest_consent, "ASK_FROM", ASK_FROM)
    settings = get_settings()
    monkeypatch.setattr(settings, "unsubscribe_secret", "pinned-test-key-do-not-use-in-prod")
    monkeypatch.setattr(settings, "api_base_url", "https://api.example.test")


@pytest.fixture
def db(engine):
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
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def account(db, created_at=OLD, prefs=None):
    user = models.User(
        email=f"consent-{uuid.uuid4()}@example.test",
        created_at=created_at,
        notification_prefs=prefs,
    )
    db.add(user)
    db.flush()
    return user


def reader(created_at=OLD, prefs=None):
    return SimpleNamespace(id=uuid.uuid4(), created_at=created_at, notification_prefs=prefs)


def saved_answer(db, user):
    db.expire_all()
    return (db.get(models.User, user.id).notification_prefs or {}).get("daily_digest")


# ------------------------------------------------------------------------ the rule


@pytest.mark.parametrize(
    ("created_at", "prefs", "now", "expected"),
    [
        # Never asked: old accounts continue for 30 days, new accounts do not start.
        (OLD, None, ASK_FROM, True),
        (OLD, {"weekly_report": False}, LAST, True),
        (OLD, None, LAST + timedelta(seconds=1), False),
        (None, None, ASK_FROM, True),
        (NEW, None, ASK_FROM, False),
        (NEW, {"closing_soon": True}, LAST, False),
        # A stored value that is not a yes or a no is not an answer.
        (NEW, {"daily_digest": None}, ASK_FROM, False),
        # An answer holds whatever the account's age or the date.
        (OLD, {"daily_digest": True}, LAST + timedelta(days=400), True),
        (NEW, {"daily_digest": True}, ASK_FROM, True),
        (OLD, {"daily_digest": False}, ASK_FROM, False),
        (NEW, {"daily_digest": False}, ASK_FROM, False),
    ],
)
def test_who_gets_the_digest(created_at, prefs, now, expected):
    assert digest_consent.wants_digest(reader(created_at, prefs), now) is expected


def test_the_real_dates_match_what_readers_are_told():
    """30 days from the first digest that can carry the button."""
    source = open(digest_consent.__file__, encoding="utf-8").read()
    assert "ASK_FROM = datetime(2026, 12, 24, tzinfo=UTC)" in source
    assert digest_consent.REPLY_WINDOW == timedelta(days=30)


# ----------------------------------------------------------------- the email button


def _layout():
    return email_layout(title="Your daily opportunity digest", body_html="<p>Roles</p>")


def test_unanswered_reader_sees_the_button_under_the_title():
    user = reader()
    html, text = digest_consent.with_keep_question(_layout(), "Roles", user, ASK_FROM)
    url = signed_url("/notifications/keep-digest", user.id, KEEP)
    assert url.startswith("https://api.example.test/notifications/keep-digest?token=")
    assert html.count("Keep sending me this") == 1 and html.count(f'href="{url}"') == 1
    assert html.index("</h1>") < html.index("Keep sending me this") < html.index("<p>Roles</p>")
    assert "press the button by 30 April" in html
    assert f"Keep sending me this: {url}" in text and text.endswith("\n\nRoles")


@pytest.mark.parametrize("prefs", [{"daily_digest": True}, {"daily_digest": False}])
def test_reader_who_answered_is_not_asked_again(prefs):
    before = (_layout(), "Roles")
    assert digest_consent.with_keep_question(*before, reader(prefs=prefs), ASK_FROM) == before


def test_no_question_without_a_working_link(monkeypatch):
    monkeypatch.setattr(get_settings(), "api_base_url", "")
    before = (_layout(), "Roles")
    assert digest_consent.with_keep_question(*before, reader(), ASK_FROM) == before


# ------------------------------------------------------------------- the confirm page


def test_opening_the_link_changes_nothing_and_its_form_records_the_yes(client, db):
    user = account(db, prefs={"weekly_report": False})
    path = signed_url("/notifications/keep-digest", user.id, KEEP).removeprefix(
        "https://api.example.test"
    )
    page = client.get(path)
    assert page.status_code == 200 and "Yes, keep sending it" in page.text
    assert saved_answer(db, user) is None

    action = re.search(r'<form method="post" action="([^"]+)"', page.text).group(1)
    assert "keep sending it" in client.post(action).text
    assert saved_answer(db, user) is True
    assert db.get(models.User, user.id).notification_prefs["weekly_report"] is False


def test_a_yes_after_the_digest_stopped_starts_it_again(client, db):
    user = account(db)
    after = LAST + timedelta(days=5)
    assert not digest_consent.wants_digest(user, after)
    client.post("/notifications/keep-digest", params={"token": make_token(user.id, KEEP)})
    db.refresh(user)
    assert digest_consent.wants_digest(user, after)


def test_each_link_does_only_its_own_job(client, db):
    user = account(db)
    unsubscribe = make_token(user.id, "daily_digest")
    for method in (client.get, client.post):
        page = method("/notifications/keep-digest", params={"token": unsubscribe})
        assert page.status_code == 200 and "didn't work" in page.text
    assert saved_answer(db, user) is None

    keep = make_token(user.id, KEEP)
    assert "didn't work" in client.post("/notifications/unsubscribe", params={"token": keep}).text
    assert db.get(models.User, user.id).notification_prefs is None


def test_bad_token_or_deleted_account_records_nothing(client, db):
    gone = account(db)
    gone.deleted_at = ASK_FROM
    db.flush()
    tokens = ["nonsense", make_token("not-a-uuid", KEEP), make_token(uuid.uuid4(), KEEP)]
    for token in [*tokens, make_token(gone.id, KEEP)]:
        page = client.post("/notifications/keep-digest", params={"token": token})
        assert page.status_code == 200 and "didn't work" in page.text
    assert saved_answer(db, gone) is None


# ---------------------------------------------------------------------- the account


def test_account_reports_the_choice_and_saves_an_answer(client, db):
    fresh = account(db, created_at=datetime.now(UTC) + timedelta(days=3650))
    app.dependency_overrides[get_current_user] = lambda: fresh
    choice = client.get("/account/me").json()["digest_choice"]
    assert choice == {"answer": None, "receiving": False, "answer_by": None}

    saved = client.patch("/account/me", json={"notification_prefs": {"daily_digest": True}})
    assert saved.json()["digest_choice"] == {"answer": True, "receiving": True, "answer_by": None}


def test_account_shows_an_existing_reader_when_the_digest_stops(client, db):
    existing = account(db, created_at=datetime(2026, 8, 1, tzinfo=UTC))
    app.dependency_overrides[get_current_user] = lambda: existing
    choice = client.get("/account/me").json()["digest_choice"]
    assert choice == {"answer": None, "receiving": True, "answer_by": "2031-04-30"}
    assert digest_consent.answer_by(existing, LAST) == date(2031, 4, 30)
    assert digest_consent.answer_by(existing, LAST + timedelta(seconds=1)) is None


# --------------------------------------------------------------------- the real send


@pytest.fixture
def digest_run(db, monkeypatch):
    """Send one real digest run and return what each reader was sent."""
    sent = {}

    def send(session, sender, to, subject, html, text, **kwargs):
        sent[to] = {"html": html, "text": text, **kwargs}
        return True

    def compose(session, user, now, picks, **kwargs):
        return SimpleNamespace(
            empty=False, opportunities=[], hackathons=[], programme_updates=[],
            reasons={}, subject="Digest", html=_layout(), text="Roles",
        )  # fmt: skip

    monkeypatch.setattr(email_outbox, "send", send)
    monkeypatch.setattr(notifications, "compose_daily_digest", compose)
    monkeypatch.setattr(notifications, "can", lambda *args: True)

    def run(users, now):
        monkeypatch.setattr(notifications, "_digest_readers", lambda *args: users)
        sent.clear()
        notifications.send_daily_digests(db, now=now)
        return dict(sent)

    return run


def test_digest_run_follows_each_readers_answer(db, digest_run):
    unanswered, agreed, refused, new, new_yes = users = [
        account(db),
        account(db, prefs={"daily_digest": True}),
        account(db, prefs={"daily_digest": False}),
        account(db, NEW),
        account(db, NEW, prefs={"daily_digest": True}),
    ]
    during = digest_run(users, ASK_FROM + timedelta(hours=12))
    assert set(during) == {unanswered.email, agreed.email, new_yes.email}
    asked = {to for to, email in during.items() if "Keep sending me this" in email["html"]}
    assert asked == {unanswered.email}
    flag = email_outbox.READER_AGREED
    assert {to: email["effects"][flag] for to, email in during.items()} == {
        unanswered.email: False,
        agreed.email: True,
        new_yes.email: True,
    }
    after = digest_run(users, LAST + timedelta(hours=12))
    assert set(after) == {agreed.email, new_yes.email}
