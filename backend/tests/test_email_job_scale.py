"""The email jobs must stay inside their time limits as accounts grow.

Both jobs used to visit every account. These tests pin what replaced that: the
work per idle account is zero queries, and nobody with news is left out.
"""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from core import models
from core.config import get_settings
from pipeline import closing_soon_alerts
from pipeline import notifications as worker
from pipeline.digest_roles import RolePool
from tests import test_email_budget as budget_tests

NOW = budget_tests.NOW
db_session = budget_tests.db_session
setup = budget_tests.setup
listing, reader = budget_tests.listing, budget_tests.reader


@pytest.fixture
def statements(db_session):
    seen = []

    def record(_conn, _cursor, statement, *_args):
        seen.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", record)
    yield seen
    event.remove(db_session.bind, "before_cursor_execute", record)


def company(db, prestige=None):
    row = models.Company(slug=f"scale-{uuid.uuid4().hex}", name="Scale", prestige_rank=prestige)
    db.add(row)
    db.flush()
    return row


def role(db, setup, employer, title="Data intern", **fields):
    return listing(db, setup, company_id=employer.id, title=title, country="IN", **fields)


def watch(db, user):
    programme = models.Programme(
        slug=f"scale-{uuid.uuid4().hex}",
        name="Research programme",
        organiser="Institute",
        category="research_internship",
        url="https://example.com/research",
    )
    db.add(programme)
    db.flush()
    db.add(models.ProgrammeWatch(user_id=user.id, programme_id=programme.id))
    db.flush()


def test_one_ranking_query_serves_every_reader(db_session, setup, statements):
    for index in range(3):
        role(db_session, setup, company(db_session, index + 1))
    pool = RolePool(db_session, NOW, NOW - timedelta(hours=72))
    first = pool.pick(NOW - timedelta(hours=24), 2, frozenset(), "IN")
    ranking = [s for s in statements if "alert_reopened_at" in s or "prestige_rank" in s]
    assert len(first) == 2 and ranking
    statements.clear()
    second = pool.pick(NOW - timedelta(hours=48), 2, frozenset({first[0].id}), "IN")
    assert first[0].id not in {o.id for o in second} and len(second) == 2
    assert len(statements) == 1  # only the chosen rows, by id
    assert "opportunities.id IN" in statements[0]


def test_a_listing_that_closed_during_the_run_gives_its_place_away(db_session, setup):
    famous, other = company(db_session, 1), company(db_session, 2)
    closing, open_role = role(db_session, setup, famous), role(db_session, setup, other)
    pool = RolePool(db_session, NOW, NOW - timedelta(hours=72))
    since = NOW - timedelta(hours=24)
    assert [o.id for o in pool.pick(since, 1, frozenset(), "IN")] == [closing.id]
    closing.closed_at = NOW
    db_session.flush()
    assert [o.id for o in pool.pick(since, 1, frozenset(), "IN")] == [open_role.id]
    open_role.status = "withdrawn"
    db_session.flush()
    assert pool.pick(since, 1, frozenset(), "IN") == []


def test_a_reopened_listing_may_be_suggested_again(db_session, setup):
    old = NOW - timedelta(days=20)
    reopened = role(
        db_session,
        setup,
        company(db_session),
        first_seen_at=old,
        last_seen_at=NOW,
        meta={"alert_reopened_at": (NOW - timedelta(hours=2)).isoformat()},
    )
    role(
        db_session,
        setup,
        company(db_session),
        title="Old intern",
        first_seen_at=old,
        last_seen_at=NOW,
    )
    pool = RolePool(db_session, NOW, NOW - timedelta(hours=72))
    picked = pool.pick(NOW - timedelta(hours=24), 5, frozenset({reopened.id}), "IN")
    assert [o.id for o in picked] == [reopened.id]


def test_readers_with_nothing_to_send_cost_no_queries_each(
    db_session, setup, statements, monkeypatch
):
    monkeypatch.setattr(get_settings(), "email_daily_budget", 0)
    counts = []
    for extra in (2, 10):
        for _ in range(extra):
            opted_out = reader(db_session, setup)
            opted_out.notification_prefs = {"daily_digest": False}
            reader(db_session, setup)
        db_session.flush()
        db_session.expire_all()
        statements.clear()
        result = worker.send_daily_digests(db_session, now=NOW)
        counts.append(len(statements))
    assert result["skipped_budget"] == 12
    assert counts[0] == counts[1]


def test_deferral_markers_are_written_once_and_never_for_a_deleted_account(db_session, setup):
    users = [reader(db_session, setup) for _ in range(3)]
    worker._mark_digest_budget_deferrals(db_session, [users[0].id], NOW)
    ids = [user.id for user in users[:2]]
    worker._mark_digest_budget_deferrals(db_session, ids, NOW + timedelta(hours=1))
    rows = db_session.scalars(
        select(models.Notification).where(models.Notification.user_id.in_([u.id for u in users]))
    ).all()
    assert {row.user_id for row in rows} == set(ids) and len(rows) == 2
    assert all(row.status == "deferred" and row.sent_at is None for row in rows)
    setup[0].remove(users[2].id)  # recipient_filters() no longer names this account
    worker._mark_digest_budget_deferrals(db_session, [users[2].id], NOW)
    assert not db_session.scalar(
        select(models.Notification.id).where(models.Notification.user_id == users[2].id)
    )


def test_a_watched_programme_is_still_checked_when_no_digest_can_go_out(
    db_session, setup, monkeypatch
):
    watcher, opted_out, idle = (reader(db_session, setup) for _ in range(3))
    opted_out.notification_prefs = {"daily_digest": False}
    watch(db_session, watcher)
    watch(db_session, opted_out)
    checked = []
    monkeypatch.setattr(
        worker, "collect_programme_watch_changes", lambda _db, user, _now: checked.append(user.id)
    )
    monkeypatch.setattr(get_settings(), "email_daily_budget", 0)
    result = worker.send_daily_digests(db_session, now=NOW)
    assert set(checked) == {watcher.id, opted_out.id} and idle.id not in checked
    assert result["skipped_budget"] == 2


def save(db, user, opportunity, *, status="saved", created_at=NOW - timedelta(days=5)):
    db.add(
        models.Bookmark(
            user_id=user.id, opportunity_id=opportunity.id, status=status, created_at=created_at
        )
    )
    db.flush()


def test_deadline_alerts_visit_exactly_the_readers_with_possible_news(db_session, setup):
    def saved(**fields):
        user = reader(db_session, setup)
        bookmark = fields.pop("bookmark", {})
        save(db_session, user, role(db_session, setup, setup[2], **fields), **bookmark)
        return user.id

    explicit = {"deadline_confidence": "explicit"}
    soon = {"deadline": NOW + timedelta(days=2), **explicit}
    news = {
        saved(**soon),
        saved(status="withdrawn"),
        saved(closed_at=NOW - timedelta(days=2)),
    }
    notice = reader(db_session, setup)  # unsaved it since, so the notice must be cancelled
    db_session.add(
        models.Notification(
            user_id=notice.id,
            opportunity_id=role(db_session, setup, setup[2]).id,
            type="saved_closed",
            channel="in_app",
            status="sent",
            sent_at=NOW,
            meta={"email_pending": True},
        )
    )
    db_session.flush()
    news.add(notice.id)
    reader(db_session, setup)
    saved(deadline=NOW + timedelta(days=9), **explicit)
    saved(deadline=NOW + timedelta(days=2), deadline_confidence="inferred")
    saved(**soon, bookmark={"status": "applied"})
    saved(closed_at=NOW - timedelta(hours=3))
    saved(closed_at=NOW - timedelta(days=9))
    saved(closed_at=NOW - timedelta(days=2), bookmark={"created_at": NOW - timedelta(days=1)})
    found = closing_soon_alerts._candidate_ids(db_session, NOW, NOW + timedelta(days=3))
    assert set(found) == news and len(found) == len(news)


def test_deadline_alerts_cost_nothing_for_readers_without_news(db_session, setup, statements):
    save(
        db_session,
        reader(db_session, setup),
        listing(
            db_session, setup, deadline=NOW + timedelta(days=9), deadline_confidence="explicit"
        ),
    )
    closing_soon_alerts.send_closing_soon_alerts(db_session, now=NOW)
    before = len(statements)
    for _ in range(12):
        reader(db_session, setup)
    statements.clear()
    result = closing_soon_alerts.send_closing_soon_alerts(db_session, now=NOW)
    assert result["users_notified"] == 0
    assert len(statements) <= before
