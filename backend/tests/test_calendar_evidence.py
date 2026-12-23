"""Pure calendar review, date and watch regressions. No database or live HTTP."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import httpx
import pytest

from core.calendar_public import build_calendar, current_calendar_item
from core.calendar_reviews import (
    load_calendar_reviews,
    record_source_observation,
    set_confirmation,
)
from core.hiring_calendar import IST, parse_calendar_date
from core.models import Programme, ProgrammeEdition
from core.programme_watches import programme_change, programme_signature
from pipeline import programme_watch_notifications as notifications
from pipeline.programme_verification import CalendarPageFetcher
from scripts.calendar_review_queue import review_queue
from scripts.refresh_calendar import apply_review
from tests.test_hiring_calendar import programme, source_programme


@pytest.mark.parametrize("status", [400, 403, 404, 410, 451])
def test_calendar_robots_redirect_and_4xx_allow_page_check(status):
    paths = []

    def get(request):
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(308, headers={"location": "/policy"})
        if request.url.path == "/policy":
            return httpx.Response(status)
        return httpx.Response(403)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        result = CalendarPageFetcher(client, sleeper=lambda _: None).fetch("https://test.org/apply")
    assert result.error_class == "access_blocked"
    assert paths == ["/robots.txt", "/policy", "/apply"]


def test_calendar_does_not_fetch_after_html_robots():
    def get(request):
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="<html>Blocked</html>")

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        result = CalendarPageFetcher(client, sleeper=lambda _: None).fetch("https://test.org/apply")
    assert result.error_class == "robots_unreachable"


def test_review_correction_is_idempotent_and_survives_source_failure():
    review = load_calendar_reviews()["cern-summer-student"]
    edition = ProgrammeEdition(year=2027, status="expected")
    now = datetime(2026, 12, 23, tzinfo=IST)
    assert apply_review(edition, review, now=now)
    assert not apply_review(edition, review, now=now)
    assert edition.status == "announced"
    assert edition.closes_at == datetime(2027, 1, 21, 22, 59, tzinfo=UTC)
    assert edition.closes_precision == "minute"
    evidence = edition.calendar_evidence
    for day in (24, 25):
        evidence = record_source_observation(
            evidence,
            url=str(review.official_url),
            checked_on=date(2026, 12, day),
            liveness="inconclusive",
            error_class="access_blocked",
        )
    assert evidence["source_issue_since"] == "2026-12-24"
    assert evidence["last_positive_confirmation"] == "2026-12-23"
    assert evidence["confirmation_method"]["method"] == "manual_review"


@pytest.mark.parametrize(
    "source,precision,zone,instant",
    [
        ("14 Mar 2027 Asia/Kolkata", "day", "Asia/Kolkata", "2027-03-14T18:29:59.999999+00:00"),
        ("14 Mar 2027 ET", "day", "America/New_York", "2027-03-15T03:59:59.999999+00:00"),
        ("28 Mar 2027 Geneva time", "day", "Europe/Zurich", "2027-03-28T21:59:59.999999+00:00"),
        (
            "14 Mar 2027 midnight Asia/Kolkata",
            "minute",
            "Asia/Kolkata",
            "2027-03-13T18:30:00+00:00",
        ),
        ("14 Mar 2027 midnight ET", "minute", "America/New_York", "2027-03-14T05:00:00+00:00"),
        (
            "28 Mar 2027 midnight Geneva time",
            "minute",
            "Europe/Zurich",
            "2027-03-27T23:00:00+00:00",
        ),
        ("14 Mar 2027 02:30 ET", None, None, None),
        ("28 Mar 2027 02:30 Europe/Zurich", None, None, None),
        ("14 Mar 2027", "day", None, "2027-03-14T18:29:59.999999+00:00"),
        ("To be announced", None, None, None),
    ],
)
def test_cutoff_precision_and_zone(source, precision, zone, instant):
    parsed = parse_calendar_date(source)
    assert parsed.precision == precision
    assert parsed.timezone == zone
    assert (parsed.end.astimezone(UTC).isoformat() if parsed.end else None) == instant


def test_watch_state_changes_emit_once_and_unwatch_cancels_pending(monkeypatch):
    edition = ProgrammeEdition(year=2027, status="expected")
    programme = Programme(
        id=1,
        slug="test",
        name="Test",
        organiser="Test",
        is_active=True,
        url="https://test.org/apply",
        editions=[edition],
    )
    now = datetime(2026, 12, 23, tzinfo=IST)
    user = SimpleNamespace(id=None, notification_prefs={}, created_at=None)
    watch = SimpleNamespace(
        programme_id=programme.id,
        programme=programme,
        notified_signature=programme_signature(programme, now=now),
    )
    watches = [watch]
    added = []
    session = SimpleNamespace(add=added.append, flush=lambda: None)
    monkeypatch.setattr(notifications, "_watches", lambda *args, **kwargs: watches)
    monkeypatch.setattr(
        notifications,
        "_pending_notifications",
        lambda *args: [item for item in added if item.meta["email_pending"]],
    )
    edition.status = "announced"
    edition.closes_at = datetime(2027, 1, 5, 12, tzinfo=IST)
    edition.closes_precision = "day"
    assert notifications.collect_programme_watch_changes(session, user, now) == 1
    assert added[0].meta["event"] == "announced"
    assert notifications.collect_programme_watch_changes(session, user, now) == 0
    watches.clear()
    edition.status = "closed"
    assert notifications.collect_programme_watch_changes(session, user, now) == 0
    assert len(added) == 1
    assert not added[0].meta["email_pending"]


def test_review_loader_rejects_duplicates_and_invalid_date_text(tmp_path):
    import json

    review = load_calendar_reviews()["cern-summer-student"].model_dump(mode="json")
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps([review, review]), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate calendar review"):
        load_calendar_reviews(path)
    review["corrected_dates"]["closes"] = "January 2027"
    path.write_text(json.dumps([review]), encoding="utf-8")
    with pytest.raises(ValueError, match="Corrected dates"):
        load_calendar_reviews(path)


def test_unstated_zone_is_null_so_every_released_client_can_format_the_day():
    item = programme(opening="2027-01-10", closing="2027-03-20", status="announced")
    item.editions[0].closes_precision = "day"
    day = date(2027, 1, 20)
    now = datetime(2027, 1, 5, tzinfo=IST)
    edition = (
        build_calendar([item], day, day, categories=[], statuses=[], q="", now=now).items[0].edition
    )
    assert (edition.closes_precision, edition.closes_timezone) == ("day", None)
    assert edition.opens_timezone is None


@pytest.mark.parametrize("day,status", [(9, "announced"), (10, "open")])
def test_a_page_confirmed_opening_day_opens_the_edition_and_tells_watchers(day, status):
    item = programme(opening="2027-01-10", closing="2027-03-20", status="announced")
    item.editions[0].calendar_evidence = set_confirmation(
        {}, method="page_check", source_url="https://example.org/", day=date(2026, 12, 23)
    )
    now = datetime(2027, 1, day, 9, tzinfo=IST)
    assert current_calendar_item(item, now).edition.status == status
    before = programme_signature(item, now=datetime(2027, 1, 8, tzinfo=IST))
    change = programme_change(before, item, now=now)
    assert (change and change["event"]) == ("open" if status == "open" else None)


def test_months_of_a_standing_rule_are_open_only_inside_the_stated_window():
    item = source_programme("rbi-research-internship")
    states = {}
    for month, day in ((8, 15), (12, 15)):
        now = datetime(2027, month, day, tzinfo=IST)
        found = build_calendar(
            [item],
            date(2027, 7, 1),
            date(2027, 12, 31),
            categories=[],
            statuses=[],
            q="",
            now=now,
        ).items
        states[month] = [entry.edition.status for entry in found]
    assert "open" in states[8]
    assert "open" not in states[12]


def test_review_queue_rechecks_an_upcoming_deadline_after_two_weeks():
    item = source_programme("upsc-cse")
    review = load_calendar_reviews()["upsc-cse"]
    apply_review(item.editions[0], review, now=datetime(2026, 12, 23, tzinfo=IST))

    def slugs(day):
        return [row["slug"] for row in review_queue([item], now=day)]

    assert slugs(datetime(2027, 1, 5, tzinfo=IST)) == []
    assert slugs(datetime(2027, 1, 8, tzinfo=IST)) == ["upsc-cse"]


def test_a_site_that_asks_not_to_be_crawled_is_not_reported_as_unreachable():
    item = programme(opening="2026-11-10", closing="2027-01-20", status="open")
    item.editions[0].calendar_evidence = record_source_observation(
        {},
        url="https://example.org/",
        checked_on=date(2026, 12, 23),
        liveness="robots_disallowed",
        error_class="robots_disallowed",
    )
    found = current_calendar_item(item, datetime(2026, 12, 23, tzinfo=IST))
    assert found.edition.status == "open"
    assert found.public_status not in {"source_unreachable", "source_closed"}
    assert found.source_issue_since is None
