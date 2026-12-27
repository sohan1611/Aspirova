"""One-click unsubscribe (core/unsubscribe.py + the /notifications/unsubscribe route).

This endpoint is deliberately UNAUTHENTICATED - Gmail POSTs to it on a reader's
behalf with no session. The token is the only thing standing between an
anonymous caller and someone else's preferences, so most of these tests are
about what a forged or tampered token must NOT achieve.
"""

import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from core import models, unsubscribe as unsubscribe_module
from core.config import get_settings
from core.unsubscribe import (
    key_fingerprint,
    list_unsubscribe_headers,
    make_token,
    unsubscribe_url,
    verify_token,
)

# Real UUIDs, because users.id is a UUID mirroring Supabase auth.users.id.
# The first version of these tests used integers and passed while the feature
# was completely broken in production.
_UID_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
_UID_B = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def _pinned_signing_key(monkeypatch):
    """Pin the explicit key so tests never depend on runner credentials.

    Production proved that letting GitHub Actions and Render derive from their
    separate DATABASE_URL strings made every verification fail, so the tests
    exercise the dedicated-secret path by default.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "unsubscribe_secret", "pinned-test-key-do-not-use-in-prod")
    monkeypatch.setattr(settings, "database_url", "postgresql://fallback.invalid/aspirova")
    monkeypatch.setattr(settings, "api_base_url", "https://api.example.test")
    monkeypatch.setattr(unsubscribe_module, "_fallback_warning_emitted", False)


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


# --------------------------------------------------------------- token round trip


def test_token_round_trips_with_explicit_unsubscribe_secret():
    token = make_token(_UID_A, "hackathon_digest")
    assert token, "signing key must be configured in this environment"
    assert verify_token(token) == (str(_UID_A), "hackathon_digest")


def test_token_signed_under_a_different_secret_fails(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "unsubscribe_secret", "first-explicit-secret")
    token = make_token(_UID_A, "daily_digest")

    monkeypatch.setattr(settings, "unsubscribe_secret", "different-explicit-secret")
    assert verify_token(token) is None


def test_key_fingerprint_is_stable_distinct_and_empty_without_a_key(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "unsubscribe_secret", "first-explicit-secret")
    first = key_fingerprint()

    assert len(first) == 12
    assert key_fingerprint() == first

    monkeypatch.setattr(settings, "unsubscribe_secret", "different-explicit-secret")
    assert key_fingerprint() != first

    monkeypatch.setattr(settings, "unsubscribe_secret", "")
    monkeypatch.setattr(settings, "database_url", "")
    assert key_fingerprint() == ""


def test_database_url_fallback_warns_only_once_per_process(monkeypatch, caplog):
    settings = get_settings()
    monkeypatch.setattr(settings, "unsubscribe_secret", "")

    with caplog.at_level("WARNING", logger="core.unsubscribe"):
        unsubscribe_module._signing_key()
        unsubscribe_module._signing_key()

    fallback_warnings = [
        record for record in caplog.records if "DATABASE_URL-derived" in record.message
    ]
    assert len(fallback_warnings) == 1
    assert "GitHub Actions and Render" in fallback_warnings[0].message


def test_token_is_bound_to_one_preference():
    """A token for one list must not silence a different one."""
    token = make_token(_UID_A, "hackathon_digest")
    user_id, preference = verify_token(token)
    assert preference == "hackathon_digest"
    assert preference != "daily_digest"


@pytest.mark.parametrize(
    "forged",
    [
        "",
        "nonsense",
        "no-dot-separator",
        "YWJj.deadbeef",  # well-formed shape, wrong signature
        "!!!not-base64!!!.deadbeef",
        ".",
        "." * 200,
    ],
)
def test_forged_tokens_are_rejected_without_raising(forged):
    """Anonymous callers reach this. Malformed input is a rejection, never a 500."""
    assert verify_token(forged) is None


def test_tampering_with_the_user_id_invalidates_the_signature():
    """The attack that matters: edit the payload to point at somebody else."""
    import base64

    original = make_token(_UID_A, "daily_digest")
    encoded, _, signature = original.partition(".")
    forged_payload = (
        base64.urlsafe_b64encode(f"{_UID_B}:daily_digest".encode()).decode().rstrip("=")
    )

    assert verify_token(f"{forged_payload}.{signature}") is None


def test_signature_of_one_user_cannot_be_replayed_for_another():
    a = make_token(_UID_A, "daily_digest")
    b = make_token(_UID_B, "daily_digest")
    assert a != b

    encoded_a, _, _ = a.partition(".")
    _, _, signature_b = b.partition(".")
    assert verify_token(f"{encoded_a}.{signature_b}") is None


# --------------------------------------------------------------- headers


def test_headers_carry_both_fields_gmail_requires():
    headers = list_unsubscribe_headers(_UID_A, "hackathon_digest")
    assert headers["List-Unsubscribe"].startswith("<http")
    assert headers["List-Unsubscribe"].endswith(">")
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_url_points_at_the_api_not_the_site():
    """The endpoint lives on the API. Pointing at the frontend would 404 for
    Gmail, which reads a non-2xx as a broken unsubscribe - the exact thing
    this change exists to fix."""
    url = unsubscribe_url(_UID_A, "daily_digest")
    assert "/notifications/unsubscribe?token=" in url


def test_headers_are_omitted_entirely_when_signing_is_unconfigured(monkeypatch):
    """A List-Unsubscribe pointing somewhere that cannot work is worse than
    none: the reader clicks, nothing happens, and they report spam instead."""
    monkeypatch.setattr("core.unsubscribe._signing_key", lambda: b"")
    assert list_unsubscribe_headers(_UID_A, "daily_digest") == {}


# --------------------------------------------------------------- endpoint effect


def test_unsubscribing_turns_off_only_the_named_preference(db_session):
    from api.notifications import _apply_unsubscribe

    user = models.User(
        email=f"unsub-{uuid.uuid4()}@example.com",
        notification_prefs={"daily_digest": True, "instant_alerts": True},
    )
    db_session.add(user)
    db_session.flush()

    outcome = _apply_unsubscribe(token=make_token(user.id, "hackathon_digest"), db=db_session)
    db_session.refresh(user)

    assert outcome == "unsubscribed"
    assert user.notification_prefs["hackathon_digest"] is False
    assert user.notification_prefs["daily_digest"] is True, "must not touch other lists"
    assert user.notification_prefs["instant_alerts"] is True


def test_invalid_token_changes_nothing_and_still_answers_200(db_session):
    """Gmail treats a non-2xx as a broken unsubscribe, and an anonymous caller
    must not learn whether a user exists."""
    from api.notifications import unsubscribe_post

    user = models.User(
        email=f"unsub-{uuid.uuid4()}@example.com",
        notification_prefs={"daily_digest": True},
    )
    db_session.add(user)
    db_session.flush()

    response = unsubscribe_post(token="forged.deadbeef", db=db_session)
    db_session.refresh(user)

    assert response.status_code == 200
    assert "didn't work" in response.body.decode()
    assert "Open email settings" in response.body.decode()
    assert user.notification_prefs == {"daily_digest": True}


def test_apply_unsubscribe_distinguishes_invalid_token_from_missing_user(db_session):
    from api.notifications import _apply_unsubscribe

    assert _apply_unsubscribe(token="forged.deadbeef", db=db_session) == "invalid"
    missing_user_token = make_token(uuid.uuid4(), "daily_digest")
    assert _apply_unsubscribe(token=missing_user_token, db=db_session) == "no_user"


# ------------------------------------------------- GET must not mutate anything


def test_get_only_asks_and_changes_nothing(db_session):
    """The reason this endpoint is split by method.

    List-Unsubscribe is fetched by machines. Gmail POSTs it (RFC 8058), but
    security scanners, link previewers and corporate mail gateways issue GETs on
    every URL they find in a message, with no human involved. While GET
    unsubscribed, any such prefetch silently opted a reader out of mail they
    never asked to stop - and adding a VISIBLE unsubscribe link to the email
    body multiplies how often that happens.
    """
    from api.notifications import unsubscribe_get

    user = models.User(
        email=f"unsub-get-{uuid.uuid4()}@example.com",
        notification_prefs={"daily_digest": True, "hackathon_digest": True},
    )
    db_session.add(user)
    db_session.flush()

    response = unsubscribe_get(token=make_token(user.id, "hackathon_digest"), db=db_session)
    db_session.refresh(user)

    assert response.status_code == 200
    assert user.notification_prefs == {
        "daily_digest": True,
        "hackathon_digest": True,
    }, "a GET must never unsubscribe - scanners issue them unprompted"


def test_get_offers_a_form_that_posts_the_same_token(db_session):
    """The confirmation has to actually work: it must POST, and it must carry
    the token in the query string, because that is where the POST handler reads
    it from and where Gmail's one-click puts it."""
    from api.notifications import unsubscribe_get

    user = models.User(email=f"unsub-form-{uuid.uuid4()}@example.com")
    db_session.add(user)
    db_session.flush()

    token = make_token(user.id, "daily_digest")
    body = unsubscribe_get(token=token, db=db_session).body.decode()

    assert 'method="post"' in body
    assert "/notifications/unsubscribe?token=" in body
    assert "<button" in body


def test_post_still_unsubscribes_in_one_shot(db_session):
    """Gmail's one-click gets no confirmation step - that is the whole contract
    of List-Unsubscribe-Post, and breaking it would put the digests back to
    being accepted and discarded."""
    from api.notifications import unsubscribe_post

    user = models.User(
        email=f"unsub-post-{uuid.uuid4()}@example.com",
        notification_prefs={"daily_digest": True},
    )
    db_session.add(user)
    db_session.flush()

    response = unsubscribe_post(token=make_token(user.id, "daily_digest"), db=db_session)
    db_session.refresh(user)

    assert response.status_code == 200
    assert (
        "daily digest (opportunities, hackathons and watched programmes)" in response.body.decode()
    )
    assert user.notification_prefs["daily_digest"] is False


def test_missing_user_is_presented_as_success(db_session):
    from api.notifications import unsubscribe_post

    response = unsubscribe_post(
        token=make_token(uuid.uuid4(), "hackathon_digest"),
        db=db_session,
    )

    assert response.status_code == 200
    assert "You've been unsubscribed." in response.body.decode()
    assert "hackathon digest" in response.body.decode()


@pytest.mark.parametrize("key", ["daily_digest", "instant_alerts", "hackathon_digest"])
def test_shared_shell_keeps_signed_unsubscribe_destination(key):
    from core.email_templates import email_layout, text_footer

    url = unsubscribe_url(_UID_A, key)
    html = email_layout(title="Preferences", body_html="", unsubscribe_url=url)
    assert f'href="{url}"' in html
    assert ">Unsubscribe</a>" in html
    assert url in text_footer(url)
    assert "account?section=notifications" in html
    assert verify_token(url.split("token=", 1)[1]) == (str(_UID_A), key)
    assert ">Unsubscribe</a>" not in email_layout(title="Account", body_html="")


@pytest.fixture
def unsubscribe_searches(db_session):
    owner = models.User(
        email=f"unsub-search-owner-{uuid.uuid4()}@example.com",
        notification_prefs={"daily_digest": True, "closing_soon": True},
    )
    other = models.User(
        email=f"unsub-search-other-{uuid.uuid4()}@example.com",
        notification_prefs={"weekly_report": True},
    )
    db_session.add_all([owner, other])
    db_session.flush()
    searches = [
        models.SavedSearch(user_id=owner.id, name="First", params={}, alerts_enabled=True),
        models.SavedSearch(user_id=owner.id, name="Second", params={}, alerts_enabled=True),
        models.SavedSearch(user_id=other.id, name="Other user's", params={}, alerts_enabled=True),
    ]
    db_session.add_all(searches)
    db_session.flush()
    return owner, other, searches


def test_saved_search_unsubscribe_disables_only_the_named_search(db_session, unsubscribe_searches):
    from api.notifications import _apply_unsubscribe

    owner, other, searches = unsubscribe_searches
    target, second, foreign = searches
    key = f"saved_search:{target.id}"
    token = make_token(owner.id, key)
    assert verify_token(token) == (str(owner.id), key)

    assert _apply_unsubscribe(token, db_session) == "unsubscribed"
    assert _apply_unsubscribe(token, db_session) == "unsubscribed"

    for row in [owner, other, *searches]:
        db_session.refresh(row)
    assert target.alerts_enabled is False
    assert second.alerts_enabled is True and foreign.alerts_enabled is True
    assert owner.notification_prefs == {"daily_digest": True, "closing_soon": True}
    assert other.notification_prefs == {"weekly_report": True}


def test_saved_search_unsubscribe_cannot_disable_another_users_search(
    db_session, unsubscribe_searches
):
    from api.notifications import _apply_unsubscribe

    owner, other, searches = unsubscribe_searches
    token = make_token(owner.id, f"saved_search:{searches[2].id}")

    assert _apply_unsubscribe(token, db_session) == "unsubscribed"

    for row in [owner, other, *searches]:
        db_session.refresh(row)
    assert all(search.alerts_enabled is True for search in searches)
    assert owner.notification_prefs == {"daily_digest": True, "closing_soon": True}
    assert other.notification_prefs == {"weekly_report": True}


def test_deleted_saved_search_unsubscribe_is_a_safe_noop(db_session, unsubscribe_searches):
    from api.notifications import _apply_unsubscribe

    owner, _, searches = unsubscribe_searches
    token = make_token(owner.id, f"saved_search:{searches[0].id}")
    db_session.delete(searches[0])
    db_session.flush()

    assert _apply_unsubscribe(token, db_session) == "unsubscribed"

    db_session.refresh(owner)
    for search in searches[1:]:
        db_session.refresh(search)
        assert search.alerts_enabled is True
    assert owner.notification_prefs == {"daily_digest": True, "closing_soon": True}


@pytest.mark.parametrize("suffix", ["abc", "", "1:2", "-1", "0", str(2**63)])
def test_malformed_saved_search_ids_are_invalid(db_session, unsubscribe_searches, suffix):
    from api.notifications import _apply_unsubscribe

    owner, _, searches = unsubscribe_searches
    token = make_token(owner.id, f"saved_search:{suffix}")

    assert _apply_unsubscribe(token, db_session) == "invalid"

    db_session.refresh(owner)
    for search in searches:
        db_session.refresh(search)
        assert search.alerts_enabled is True
    assert owner.notification_prefs == {"daily_digest": True, "closing_soon": True}


@pytest.mark.parametrize("key", ["closing_soon", "weekly_report"])
def test_new_notification_unsubscribe_changes_only_the_named_preference(db_session, key):
    from api.notifications import _apply_unsubscribe

    original = {"daily_digest": True, "closing_soon": True, "weekly_report": True}
    user = models.User(
        email=f"unsub-new-key-{uuid.uuid4()}@example.com", notification_prefs=original
    )
    db_session.add(user)
    db_session.flush()

    assert _apply_unsubscribe(make_token(user.id, key), db_session) == "unsubscribed"

    db_session.refresh(user)
    assert user.notification_prefs == {**original, key: False}


@pytest.mark.parametrize(
    "key,expected",
    [
        (
            "closing_soon",
            "You won't get updates about your saved opportunities (deadline reminders, "
            "closures and safety warnings) by email any more. In-app warnings stay on. "
            "You can turn them back on in your account settings.",
        ),
        (
            "weekly_report",
            "You won't get the weekly career report any more. "
            "You can turn it back on in your account settings.",
        ),
        (
            "saved_search:42",
            "You won't get alerts for this saved search any more. "
            "You can turn them back on under Saved searches in your account.",
        ),
    ],
)
def test_new_unsubscribe_confirmation_copy(key, expected):
    from api.notifications import _unsubscribe_detail

    assert _unsubscribe_detail(key) == expected


def test_every_email_switch_on_the_account_page_can_be_saved() -> None:
    """The API refuses unknown preferences, so a switch added only to the site would never save."""
    source = Path(__file__).parents[2] / "frontend" / "lib" / "notificationPrefs.ts"
    keys = re.search(r"NOTIFICATION_KEYS = \[(.*?)\]", source.read_text(encoding="utf-8"))[1]
    switches = set(re.findall(r'"(\w+)"', keys))
    assert switches and switches <= unsubscribe_module.NOTIFICATION_PREFERENCE_KEYS
