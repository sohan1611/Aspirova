"""Career calendar, preparation checklists, the private link and reminders (N02, N06)."""

import json
import logging
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from api import career_calendar as api
from api import middleware
from api.account import enforce_account_export_limit
from api.auth import get_current_user
from api.deps import get_db
from api.main import app
from core import career_calendar, models, programme_requirements
from core.account_deletion import tombstone_account
from core.career_calendar import Entry, build_feed
from core.hiring_calendar import IST
from core.programme_requirements import PATH, validate_requirements
from pipeline import closing_soon_alerts
from pipeline.closing_soon_alerts import send_closing_soon_alerts

YEAR = datetime.now(IST).year


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def now():
    # Midday, so "in two days" never crosses midnight in either zone.
    return datetime.now(IST).replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture
def user(db_session):
    row = models.User(email=f"career-{uuid.uuid4()}@example.com", display_name="Private Name")
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def other(db_session):
    row = models.User(email=f"career-other-{uuid.uuid4()}@example.com")
    db_session.add(row)
    db_session.flush()
    return row


def make_programme(db_session, closes, *, precision="day", status="open", zone=None, **values):
    programme = models.Programme(
        slug=f"career-{uuid.uuid4().hex}",
        name=values.pop("name", "Fellowship; one, two"),
        organiser="Organiser",
        category="fellowship",
        url="https://example.com/programme",
        eligibility="Final-year students",
        **values,
    )
    programme.editions = [
        models.ProgrammeEdition(
            year=YEAR,
            status=status,
            closes_at=closes,
            closes_precision=precision,
            closes_timezone=zone,
        )
    ]
    db_session.add(programme)
    db_session.flush()
    return programme


def make_listing(db_session, deadline, **values):
    slug = f"career-listing-{uuid.uuid4().hex}"
    row = models.Opportunity(
        **{
            "slug": slug,
            "title": "Summer internship",
            "title_normalized": "summer internship",
            "apply_url": f"https://example.com/{slug}",
            "status": "active",
            "deadline": deadline,
            "deadline_confidence": "explicit",
            **values,
        }
    )
    db_session.add(row)
    db_session.flush()
    return row


def watch(db_session, user, programme):
    db_session.add(models.ProgrammeWatch(user_id=user.id, programme_id=programme.id))
    db_session.flush()


def save(db_session, user, listing, status="saved"):
    db_session.add(models.Bookmark(user_id=user.id, opportunity_id=listing.id, status=status))
    db_session.flush()


@pytest.fixture
def programme(db_session, now):
    return make_programme(db_session, now + timedelta(days=2))


@pytest.fixture
def signed_in(user):
    return {"user": user}


@pytest.fixture
def client(db_session, signed_in, monkeypatch):
    monkeypatch.setattr(middleware, "get_redis", lambda: None)
    monkeypatch.setattr(api, "get_redis", lambda: None)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: signed_in["user"]
    app.dependency_overrides[enforce_account_export_limit] = lambda: signed_in["user"]
    try:
        yield TestClient(app)
    finally:
        for dependency in (get_db, get_current_user, enforce_account_export_limit):
            app.dependency_overrides.pop(dependency, None)


def tasks_path(programme, suffix=""):
    return f"/career-calendar/programmes/{programme.slug}/{YEAR}{suffix}"


# --- Source tasks ----------------------------------------------------------


def test_shipped_requirements_are_valid_and_match_real_programmes():
    rows = validate_requirements(json.loads(PATH.read_text(encoding="utf-8")))
    registry = json.loads((PATH.parent / "programmes.json").read_text(encoding="utf-8"))
    entries = next(value for value in registry.values() if isinstance(value, list))
    metadata = (PATH.parent / "hiring_calendar_metadata.json").read_text(encoding="utf-8")
    slugs = {entry["slug"] for entry in entries}
    assert rows
    assert [r["slug"] for r in rows if r["slug"] not in slugs and r["slug"] not in metadata] == []


@pytest.mark.parametrize(
    "change",
    [
        {"source_url": None},
        {"source_url": "http://example.com"},
        {"source_quote": " "},
        {"kind": "essay"},
        {"basis": "certain"},
        {"key": "check-eligibility"},
        {"reviewed_on": "yesterday"},
        {"extra": 1},
    ],
)
def test_official_tasks_need_evidence(change):
    row = {
        "slug": "x",
        "key": "cv",
        "kind": "document",
        "label": "CV",
        "basis": "official",
        "edition_year": None,
        "source_url": "https://example.com",
        "source_quote": "Send a CV",
        "reviewed_on": "2026-12-23",
    }
    assert validate_requirements([row]) == [row]
    with pytest.raises(ValueError):
        validate_requirements([{**row, **change}])
    with pytest.raises(ValueError, match="duplicate"):
        validate_requirements([row, dict(row)])


def use_requirement(monkeypatch, programme, **changes):
    row = {
        "slug": programme.slug,
        "key": "cv",
        "kind": "document",
        "label": "CV in English",
        "basis": "official",
        "edition_year": None,
        "source_url": "https://example.com/apply",
        "source_quote": "Send a CV",
        "reviewed_on": "2026-12-23",
        **changes,
    }
    rows = {programme.slug: [row]} if changes.get("key", "cv") else {}
    monkeypatch.setattr(programme_requirements, "_requirements", lambda: rows)


def test_public_tasks_separate_official_from_suggested(client, programme, monkeypatch):
    use_requirement(monkeypatch, programme)
    response = client.get(f"/programme/{programme.slug}/preparation?year={YEAR}")
    tasks = {task["key"]: task for task in response.json()["tasks"]}
    assert tasks["cv"]["basis"] == "official"
    assert tasks["cv"]["detail"] == "Send a CV"
    assert tasks["check-eligibility"]["basis"] == "suggested"
    assert client.get(f"/programme/{programme.slug}/preparation?year=2001").status_code == 404
    assert client.get(f"/programme/missing/preparation?year={YEAR}").status_code == 404


def test_source_change_keeps_note_and_flags_the_tick(client, programme, monkeypatch):
    use_requirement(monkeypatch, programme)
    path = tasks_path(programme, "/cv")
    saved = client.put(path, json={"done": True, "note": "Ask Priya"}).json()
    assert saved["done"] and not saved["updated_since_done"]

    use_requirement(monkeypatch, programme, label="CV of one page")
    task = client.get(tasks_path(programme)).json()["tasks"][0]
    assert (task["label"], task["note"], task["done"]) == ("CV of one page", "Ask Priya", True)
    assert task["updated_since_done"]
    # Editing the note is not a fresh look at the requirement; ticking again is.
    assert client.put(path, json={"note": "Asked"}).json()["updated_since_done"]
    assert not client.put(path, json={"done": True}).json()["updated_since_done"]

    use_requirement(monkeypatch, programme, key="")
    kept = client.get(tasks_path(programme)).json()["tasks"][-1]
    assert kept["withdrawn"] and kept["note"] == "Asked" and kept["label"] == "CV of one page"
    cleared = client.put(path, json={"done": False, "note": ""})
    assert cleared.status_code == 200 and cleared.json()["id"] is None
    assert all(task["key"] != "cv" for task in client.get(tasks_path(programme)).json()["tasks"])
    assert client.put(path, json={"done": True}).status_code == 404


def test_clearing_a_source_task_leaves_no_row(client, db_session, user, programme, monkeypatch):
    use_requirement(monkeypatch, programme)
    client.put(tasks_path(programme, "/cv"), json={"done": True})
    client.put(tasks_path(programme, "/cv"), json={"done": False})
    assert (
        db_session.scalar(
            select(models.PreparationItem.id).where(models.PreparationItem.user_id == user.id)
        )
        is None
    )


# --- Own tasks and isolation ----------------------------------------------


def test_own_task_lifecycle(client, programme):
    created = client.post(tasks_path(programme), json={"title": "  Draft essay ", "note": " "})
    assert created.status_code == 201
    task = created.json()
    assert (task["label"], task["note"], task["basis"]) == ("Draft essay", None, "own")
    path = f"/career-calendar/tasks/{task['id']}"
    due = f"{YEAR + 1}-01-02"
    assert client.patch(path, json={"due_on": due}).json()["due_on"] == due
    changed = client.patch(path, json={"title": "Final essay", "done": True}).json()
    assert (changed["label"], changed["due_on"], changed["done"]) == ("Final essay", due, True)
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"title": " "}, {"title": "x" * 161}, {"title": "x", "note": "x" * 2001}, {"note": "x"}],
)
def test_invalid_own_tasks_are_refused(client, programme, body):
    assert client.post(tasks_path(programme), json=body).status_code == 422


def test_another_reader_cannot_see_or_change_tasks(client, signed_in, other, programme):
    task = client.post(tasks_path(programme), json={"title": "Mine", "note": "secret"}).json()
    client.put(tasks_path(programme, "/check-eligibility"), json={"note": "secret"})
    signed_in["user"] = other
    assert "secret" not in client.get(tasks_path(programme)).text
    assert "Mine" not in client.get(tasks_path(programme)).text
    path = f"/career-calendar/tasks/{task['id']}"
    assert client.patch(path, json={"done": True}).status_code == 404
    assert client.delete(path).status_code == 404
    assert client.get("/career-calendar").json()["items"] == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/career-calendar"),
        ("get", "/career-calendar/programmes/x/2027"),
        ("post", "/career-calendar/programmes/x/2027"),
        ("put", "/career-calendar/programmes/x/2027/cv"),
        ("patch", "/career-calendar/tasks/1"),
        ("delete", "/career-calendar/tasks/1"),
        ("post", "/career-calendar/feed"),
        ("delete", "/career-calendar/feed"),
    ],
)
def test_private_routes_require_sign_in(method, path):
    app.dependency_overrides[get_db] = lambda: None
    try:
        response = getattr(TestClient(app), method)(path)
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store"


def test_caps(client, programme, monkeypatch):
    monkeypatch.setattr(api, "MAX_OWN_TASKS_PER_EDITION", 2)
    monkeypatch.setattr(api, "MAX_ITEMS_PER_USER", 3)
    codes = [
        client.post(tasks_path(programme), json={"title": str(n)}).status_code for n in range(3)
    ]
    assert codes == [201, 201, 409]
    path = tasks_path(programme, "/check-eligibility")
    assert client.put(path, json={"done": True}).status_code == 200
    assert client.put(path, json={"note": "still editable at the cap"}).status_code == 200


# --- Calendar --------------------------------------------------------------


def test_calendar_has_one_entry_per_thing_and_no_invented_days(
    client, db_session, user, programme, now
):
    watch(db_session, user, programme)
    month_only = make_programme(db_session, now + timedelta(days=40), precision="month")
    expected = make_programme(db_session, now + timedelta(days=40), status="expected")
    unannounced = make_programme(db_session, None, precision=None, status="expected")
    for row in (month_only, expected, unannounced):
        watch(db_session, user, row)
    day = make_listing(db_session, now + timedelta(days=5))
    inferred = make_listing(db_session, now + timedelta(days=5), deadline_confidence="inferred")
    undated = make_listing(db_session, None, deadline_confidence="unknown")
    closed = make_listing(db_session, now + timedelta(days=5), closed_at=now)
    rejected = make_listing(db_session, now + timedelta(days=5))
    for row in (day, inferred, undated, closed):
        save(db_session, user, row)
    save(db_session, user, rejected, "rejected")
    task = client.post(
        tasks_path(programme),
        json={"title": "Essay", "due_on": (now + timedelta(days=1)).date().isoformat()},
    ).json()

    response = client.get("/career-calendar")
    body = response.json()
    assert response.headers["cache-control"] == "private, no-store"
    assert "authorization" in response.headers["vary"].lower()
    assert [item["id"] for item in body["items"]] == [
        f"task-{task['id']}@aspirova.org",
        f"{programme.slug}-{YEAR}-0@aspirova.org",
        f"{day.slug}@aspirova.org",
    ]
    assert all(item["precision"] == "day" and item["at"] is None for item in body["items"])
    reasons = {
        item["programme_slug"] or item["opportunity_slug"]: item["reason"]
        for item in body["undated"]
    }
    assert reasons == {
        month_only.slug: "month",
        expected.slug: "estimate",
        unannounced.slug: "not_announced",
        inferred.slug: "estimate",
        undated.slug: "no_deadline",
    }
    assert body["reminders_enabled"] is False and body["feed"] == {"created_at": None}


def test_minute_deadline_uses_the_source_zone(db_session, user, now):
    # 23:59 anywhere on Earth is already the next day in India.
    cutoff = datetime(now.year, now.month, now.day, 11, 59, tzinfo=UTC) + timedelta(days=5)
    listing = make_listing(
        db_session,
        cutoff,
        meta={"deadline_precision": "minute", "deadline_timezone": "Etc/GMT+12"},
    )
    save(db_session, user, listing)
    (entry,) = career_calendar.collect(db_session, user.id, now).entries
    assert entry.at == cutoff
    assert entry.on == cutoff.date() - timedelta(days=1)


# --- iCalendar -------------------------------------------------------------


def test_feed_golden_file():
    changed = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)
    feed = build_feed(
        [
            Entry("day@aspirova.org", "closes", "A, B; C\\D", date(2027, 1, 5), changed_at=changed),
            Entry(
                "minute@aspirova.org",
                "listing",
                "Role",
                date(2027, 1, 5),
                at=datetime(2027, 1, 5, 12, 30, tzinfo=UTC),
                changed_at=changed,
                cancelled=True,
                opportunity_slug="role",
                context="Company",
            ),
        ]
    )
    assert feed == (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Aspirova//Career calendar//EN\r\n"
        "CALSCALE:GREGORIAN\r\nX-WR-CALNAME:Aspirova career calendar\r\n"
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H\r\nX-PUBLISHED-TTL:PT12H\r\n"
        "BEGIN:VEVENT\r\nUID:day@aspirova.org\r\nDTSTAMP:20261201T063000Z\r\n"
        "LAST-MODIFIED:20261201T063000Z\r\nDTSTART;VALUE=DATE:20270105\r\n"
        "DTEND;VALUE=DATE:20270106\r\nSUMMARY:Deadline: A\\, B\\; C\\\\D\r\n"
        "DESCRIPTION:Check the exact time on the official page.\\nhttps://www.aspirov\r\n"
        " a.org/my-calendar\r\nURL:https://www.aspirova.org/my-calendar\r\n"
        "TRANSP:TRANSPARENT\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nUID:minute@aspirova.org\r\nDTSTAMP:20261201T063000Z\r\n"
        "LAST-MODIFIED:20261201T063000Z\r\nDTSTART:20270105T120000Z\r\n"
        "DTEND:20270105T123000Z\r\nSUMMARY:Deadline: Role (Company)\r\n"
        "DESCRIPTION:https://www.aspirova.org/opportunity/role\r\n"
        "URL:https://www.aspirova.org/opportunity/role\r\nSTATUS:CANCELLED\r\n"
        "TRANSP:TRANSPARENT\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def test_feed_folds_by_octets_without_breaking_characters():
    title = "पाठ्यक्रम छात्रवृत्ति " * 12
    feed = build_feed([Entry("x@aspirova.org", "task", title, date(2027, 1, 5))])
    assert all(len(line.encode()) <= 75 for line in feed.split("\r\n"))
    assert title in feed.replace("\r\n ", "")


def feed_path(client):
    return client.post("/career-calendar/feed").json()["url"].partition(".com")[2]


def test_feed_lifecycle(client, db_session, user, programme, now):
    watch(db_session, user, programme)
    task = client.post(
        tasks_path(programme),
        json={"title": "Essay", "note": "private note", "due_on": now.date().isoformat()},
    ).json()
    first = feed_path(client)
    token = first.rsplit("/", 1)[1].removesuffix(".ics")
    stored = db_session.scalar(
        select(models.CalendarFeed.token_hash).where(models.CalendarFeed.user_id == user.id)
    )
    assert token not in stored and len(stored) == 64

    response = client.get(first)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in response.headers["x-robots-tag"]
    assert f"UID:task-{task['id']}@aspirova.org" in response.text
    unfolded = response.text.replace("\r\n ", "")
    assert f"UID:{programme.slug}-{YEAR}-0@aspirova.org" in unfolded
    for private in ("private note", user.email, "Private Name", str(user.id)):
        assert private not in unfolded
    etag = {"If-None-Match": response.headers["etag"]}
    assert client.get(first, headers=etag).status_code == 304
    # The page and the export say a link exists, never what it is.
    assert token not in client.get("/career-calendar").text
    exported = client.get("/account/export").json()
    assert exported["private_calendar_link_created_at"]
    assert exported["preparation_tasks"][0]["note"] == "private note"
    assert token not in json.dumps(exported) and stored not in json.dumps(exported)

    second = feed_path(client)
    assert client.get(second).status_code == 200
    unknown = client.get(f"/career-calendar/feed/{'x' * 43}.ics")
    for dead in (first, "/career-calendar/feed/short.ics"):
        response = client.get(dead)
        assert (response.status_code, response.text) == (404, unknown.text)
    assert client.delete("/career-calendar/feed").status_code == 204
    assert client.get(second).status_code == 404


def test_account_deletion_removes_tasks_and_kills_the_link(client, db_session, user, programme):
    client.post(tasks_path(programme), json={"title": "Essay"})
    path = feed_path(client)
    tombstone_account(db_session, user.id)
    assert client.get(path).status_code == 404
    for model in (models.PreparationItem, models.CalendarFeed):
        assert db_session.scalar(select(model).where(model.user_id == user.id)) is None


def test_withdrawn_dates_are_cancelled_and_unsaved_ones_disappear(
    client, db_session, user, programme, now
):
    listing = make_listing(db_session, now + timedelta(days=5))
    save(db_session, user, listing)
    watch(db_session, user, programme)
    path = feed_path(client)
    assert "STATUS:CANCELLED" not in client.get(path).text
    listing.status = "withdrawn"
    programme.editions[0].status = "discontinued"
    db_session.flush()
    assert client.get(path).text.count("STATUS:CANCELLED") == 2
    db_session.delete(db_session.get(models.Bookmark, (user.id, listing.id)))
    client.delete(f"/calendar/{programme.slug}/watch")
    db_session.flush()
    assert "VEVENT" not in client.get(path).text


def test_feed_never_contains_an_unconfirmed_date(client, db_session, user, now):
    for values in ({"precision": "month"}, {"precision": "unknown"}, {"status": "expected"}):
        watch(db_session, user, make_programme(db_session, now + timedelta(days=3), **values))
    save(
        db_session,
        user,
        make_listing(db_session, now + timedelta(days=3), deadline_confidence="inferred"),
    )
    assert "VEVENT" not in client.get(feed_path(client)).text


@pytest.mark.parametrize("name", ["uvicorn.access", "uvicorn.error"])
def test_the_link_is_redacted_from_server_logs(name):
    logger, records = logging.getLogger(name), []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record.getMessage())
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    token = "secret-token_" + "x" * 30
    try:
        logger.info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:1",
            "GET",
            f"/career-calendar/feed/{token}.ics?x=1",
            "1.1",
            200,
        )
        logger.info(f"failed /career-calendar/feed/{token}.ics")
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/health", "1.1", 200)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    assert len(records) == 3 and "/health" in records[2]
    assert not any(token in record for record in records)
    assert "/career-calendar/feed/[redacted]" in records[0]


def test_feed_rate_limit(client, monkeypatch):
    monkeypatch.setattr(api, "FEED_REQUESTS_PER_TOKEN", 1)
    path = feed_path(client)
    assert [client.get(path).status_code for _ in range(2)] == [200, 429]


# --- Reminders -------------------------------------------------------------


@pytest.fixture
def mail(monkeypatch):
    sent = []

    def deliver(to, subject, html, text, headers=None):
        sent.append({"to": to, "subject": subject, "html": html, "text": text, "headers": headers})
        return True

    monkeypatch.setattr(closing_soon_alerts, "send_email", deliver)
    monkeypatch.setattr("core.unsubscribe._signing_key", lambda: b"career-test-key")
    return sent


def opt_in(db_session, user, **prefs):
    user.notification_prefs = {"career_reminders": True, **prefs}
    db_session.flush()


def mine(mail, user):
    return [message for message in mail if message["to"] == user.email]


@pytest.mark.parametrize("prefs", [None, {}, {"career_reminders": False}, {"closing_soon": True}])
def test_reminders_are_off_unless_chosen(db_session, user, programme, now, mail, prefs):
    watch(db_session, user, programme)
    user.notification_prefs = prefs
    db_session.flush()
    send_closing_soon_alerts(db_session, now=now)
    assert mine(mail, user) == []


def test_reminder_is_sent_once_and_again_only_for_a_new_date(
    client, db_session, user, programme, now, mail
):
    opt_in(db_session, user)
    watch(db_session, user, programme)
    send_closing_soon_alerts(db_session, now=now)
    send_closing_soon_alerts(db_session, now=now)
    (message,) = mine(mail, user)
    assert message["subject"] == "1 career calendar date in the next 3 days"
    assert "career calendar reminders" in message["text"]
    assert "you saved these listings" not in message["text"]
    (notice,) = client.get("/notifications").json()["items"]
    assert notice["type"] == "career_reminder" and programme.name in notice["body"]
    assert notice["programme_slug"] == programme.slug

    programme.editions[0].closes_at = now + timedelta(days=3)
    db_session.flush()
    send_closing_soon_alerts(db_session, now=now)
    assert len(mine(mail, user)) == 2


def test_one_email_covers_saved_listings_and_reminders(
    client, db_session, user, programme, now, mail
):
    opt_in(db_session, user)
    watch(db_session, user, programme)
    listing = make_listing(db_session, now + timedelta(days=2), title="Saved role")
    save(db_session, user, listing)
    send_closing_soon_alerts(db_session, now=now)
    (message,) = mine(mail, user)
    assert message["text"].count("Saved role") == 1
    assert "On your career calendar" in message["text"]
    # Its unsubscribe link turns off both lists the email carried, and nothing else.
    link = message["headers"]["List-Unsubscribe"].strip("<>").partition(".com")[2]
    assert client.post(link).status_code == 200
    db_session.refresh(user)
    assert user.notification_prefs == {"career_reminders": False, "closing_soon": False}


def test_career_only_when_saved_updates_are_off(client, db_session, user, programme, now, mail):
    opt_in(db_session, user, closing_soon=False)
    watch(db_session, user, programme)
    save(db_session, user, make_listing(db_session, now + timedelta(days=2), title="Saved role"))
    send_closing_soon_alerts(db_session, now=now)
    (message,) = mine(mail, user)
    assert "Saved role" not in message["text"]
    link = message["headers"]["List-Unsubscribe"].strip("<>").partition(".com")[2]
    client.post(link)
    db_session.refresh(user)
    assert user.notification_prefs == {"career_reminders": False, "closing_soon": False}


def test_tasks_are_reminded_unless_done_or_far_away(client, db_session, user, programme, now, mail):
    opt_in(db_session, user)
    for title, days, done in (("Due", 1, False), ("Done", 1, True), ("Later", 9, False)):
        client.post(
            tasks_path(programme),
            json={
                "title": title,
                "due_on": (now + timedelta(days=days)).date().isoformat(),
                "done": done,
            },
        )
    send_closing_soon_alerts(db_session, now=now)
    (message,) = mine(mail, user)
    assert "Due" in message["text"]
    assert "Done" not in message["text"] and "Later" not in message["text"]


@pytest.mark.parametrize("change", ["unwatch", "off", "moved", "withdrawn", "tick", "delete"])
def test_queued_reminder_is_rechecked_before_delivery(
    client, db_session, user, programme, now, mail, monkeypatch, change
):
    from core import email_outbox

    opt_in(db_session, user)
    task = None
    if change in {"tick", "delete"}:
        due = (now + timedelta(days=1)).date().isoformat()
        task = client.post(tasks_path(programme), json={"title": "Essay", "due_on": due}).json()
    else:
        watch(db_session, user, programme)
    monkeypatch.setattr(closing_soon_alerts, "send_email", lambda *a, **kw: False)
    send_closing_soon_alerts(db_session, now=now)
    row = db_session.scalar(select(models.EmailOutbox).where(models.EmailOutbox.user_id == user.id))
    assert row.status not in {"sent", "suppressed"}

    if change == "unwatch":
        client.delete(f"/calendar/{programme.slug}/watch")
    elif change == "off":
        user.notification_prefs = {"career_reminders": False}
    elif change == "moved":
        programme.editions[0].closes_at = now + timedelta(days=20)
    elif change == "withdrawn":
        programme.editions[0].status = "discontinued"
    elif change == "tick":
        client.patch(f"/career-calendar/tasks/{task['id']}", json={"done": True})
    else:
        client.delete(f"/career-calendar/tasks/{task['id']}")
    db_session.flush()

    calls = []
    email_outbox.attempt_delivery(
        db_session,
        row.id,
        sender=lambda *a, **kw: calls.append(a) or True,
        now=now + timedelta(hours=2),
    )
    db_session.refresh(row)
    assert calls == [] and row.status == "suppressed"
