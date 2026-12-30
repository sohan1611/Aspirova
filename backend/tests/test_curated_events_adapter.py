"""Reviewed organiser events: a listing appears only while its own page confirms it."""

import copy
import json
import re
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import models
from core.adapters import NormalizedListing, RawListing
from core.eligibility import is_eligible_experienced_only
from core.freshness import DEFAULT_CADENCE, SOURCE_CADENCE
from core.opportunity_filters import competition_filters
from core.trust import SOURCES as TRUST_SOURCES
from crawlers import runner
from crawlers.common import MAX_DEADLINE_HORIZON
from crawlers.coverage import coverage_from_adapter, coverage_line
from crawlers.curated_events import CuratedEventsAdapter, load_events
from pipeline.competition_signals import merge_competition_signals
from pipeline.expire import FULL_INVENTORY_SOURCES
from pipeline.retirement import ROLLING_WINDOW_SOURCES
from scripts.seed_companies import _AGGREGATOR_SOURCES, _DISABLED_AGGREGATORS

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
EVENT = {
    "external_id": "test-race-2027",
    "title": "Test Race",
    "organiser": "Test Isolation Organiser",
    "organiser_domain": "organiser.example",
    "page_url": "https://race.example/2027/",
    "apply_url": "https://race.example/2027/?utm_source=aspirova",
    "confirm_text": "Test Race 2027",
    "category": "hackathon",
    "description": "A race. Everyone must be aged 18 or over.",
    "starts_at": "2027-01-29T15:00:00Z",
    "ends_at": "2027-02-01T15:00:00Z",
    "registration_closes_at": "2027-01-30T15:00:00Z",
    "team_min": 1,
    "team_size": 4,
    "is_online": True,
    "is_paid": False,
    "eligibility": ["Anyone aged 18 or over"],
    "prizes": [
        {"rank": "1st place", "cash": 700, "currency": "USD"},
        {"rank": "Class winner", "cash": 50, "currency": "USD"},
    ],
    "checked_at": "2026-12-28",
}


def _event(**changes) -> dict:
    return copy.deepcopy(EVENT) | changes


@pytest.fixture
def make_adapter(tmp_path, monkeypatch):
    """An adapter over given events, with canned pages and no real sleeping."""

    def make(events, *, page=(200, "<h1>Test Race 2027</h1>"), robots=(404, ""), now=NOW):
        path = tmp_path / "events.json"
        path.write_text(json.dumps({"version": 1, "events": events}), encoding="utf-8")
        adapter = CuratedEventsAdapter(path=path, now=lambda: now, sleeper=lambda _seconds: None)
        adapter.requested = []

        def fake_get(url: str) -> httpx.Response:
            adapter.requested.append(url)
            answer = robots if url.endswith("/robots.txt") else page
            if isinstance(answer, dict):
                answer = answer[url]
            if isinstance(answer, Exception):
                raise answer
            status, body = answer
            return httpx.Response(status, text=body, request=httpx.Request("GET", url))

        monkeypatch.setattr(adapter._client, "get", fake_get)
        return adapter

    return make


def _coverage(adapter, listings) -> dict:
    return coverage_from_adapter(adapter, "curated_events", len(listings), health=adapter.health())


def test_open_event_is_returned_after_its_page_confirms_it(make_adapter):
    adapter = make_adapter([_event()])
    listings = adapter.fetch()

    assert [(raw.external_id, raw.source_url) for raw in listings] == [
        ("test-race-2027", "https://race.example/2027/")
    ]
    assert adapter.requested == ["https://race.example/robots.txt", "https://race.example/2027/"]
    assert adapter.health() == "ok"
    coverage = _coverage(adapter, listings)
    assert coverage["status"] == "complete"
    assert coverage_line("curated_events", coverage) == "COVERAGE: curated_events 1/1 (100%)"


@pytest.mark.parametrize("closes_at", ["2026-12-28T11:59:59Z", "2026-12-28T12:00:00Z"])
def test_closed_registration_is_skipped_without_a_request_and_is_healthy(make_adapter, closes_at):
    adapter = make_adapter([_event(registration_closes_at=closes_at)])

    assert adapter.fetch() == []
    assert adapter.requested == []
    assert adapter.health() == "ok"
    coverage = _coverage(adapter, [])
    assert (coverage["status"], coverage["expected_total"]) == ("complete", 0)


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"page": (404, "Test Race 2027")}, "http_404"),
        ({"page": (301, "Test Race 2027")}, "http_301"),
        ({"page": (503, "Test Race 2027")}, "http_503"),
        ({"page": httpx.ConnectError("down")}, "request_error"),
        ({"page": (200, "<h1>Event cancelled</h1>")}, "confirm_text_missing"),
        ({"robots": (200, "User-agent: *\nDisallow: /2027/")}, "robots_disallowed"),
        ({"robots": (503, "")}, "robots_unreachable"),
    ],
)
def test_unconfirmed_event_is_not_a_sighting(make_adapter, answers, reason):
    adapter = make_adapter([_event()], **answers)

    assert adapter.fetch() == []
    assert adapter.health() == "degraded"
    if reason.startswith("robots_"):
        assert adapter.requested == ["https://race.example/robots.txt"]
    coverage = _coverage(adapter, [])
    assert coverage["status"] == "partial"
    assert coverage["details"] == {"failed_checks": {"test-race-2027": reason}}
    assert reason in coverage["note"]


def test_one_failed_check_does_not_hold_back_the_other_events(make_adapter):
    other = _event(external_id="other", page_url="https://race.example/other/")
    adapter = make_adapter(
        [_event(), other],
        page={
            "https://race.example/2027/": (404, ""),
            "https://race.example/other/": (200, "Test Race 2027"),
        },
    )

    assert [raw.external_id for raw in adapter.fetch()] == ["other"]
    assert adapter.health() == "degraded"


def test_parse_fills_every_field_the_site_reads(make_adapter):
    adapter = make_adapter([_event()])
    listing = adapter.parse(adapter.fetch()[0])

    assert (listing.title, listing.category) == ("Test Race", "hackathon")
    assert listing.company_name == "Test Isolation Organiser"
    assert listing.company_domain == "organiser.example"
    assert (listing.location, listing.is_remote) == ("Online", True)
    assert listing.source_url == "https://race.example/2027/"
    assert listing.apply_url == "https://race.example/2027/?utm_source=aspirova"
    assert listing.posted_at is None
    assert listing.deadline == datetime(2027, 1, 30, 15, tzinfo=UTC)
    assert listing.deadline_confidence == "explicit"
    assert listing.meta == {
        "platform": "curated_events",
        "is_online": True,
        "is_paid": False,
        "team_min": 1,
        "team_size": 4,
        "eligibility": ["Anyone aged 18 or over"],
        "prizes": EVENT["prizes"],
        "starts_at": "2027-01-29T15:00:00+00:00",
        "ends_at": "2027-02-01T15:00:00+00:00",
    }


def test_content_hash_changes_only_when_the_entry_does(make_adapter):
    first = make_adapter([_event()]).fetch()[0].content_hash
    # Another day, and a page whose team count has moved on.
    later = make_adapter([_event()], page=(200, "Test Race 2027, 40 teams"), now=NOW + timedelta(9))
    assert later.fetch()[0].content_hash == first
    edited = make_adapter([_event(title="Test Race II")])
    assert edited.fetch()[0].content_hash != first


def test_source_is_registered_everywhere_and_absence_never_closes_it():
    assert runner.AGGREGATOR_ADAPTERS["curated_events"] is CuratedEventsAdapter
    assert runner.AGGREGATOR_SOURCE_RESERVE_SECONDS["curated_events"] == 60.0
    assert _AGGREGATOR_SOURCES["curated_events"][0] == "curated_events"
    assert "curated_events" not in _DISABLED_AGGREGATORS
    assert SOURCE_CADENCE["curated_events"] is DEFAULT_CADENCE
    assert "curated_events" in TRUST_SOURCES
    assert "curated_events" not in FULL_INVENTORY_SOURCES | ROLLING_WINDOW_SOURCES


# The checks below read the real data file, so a bad entry fails here first.


def test_event_ids_are_unique():
    ids = [event["external_id"] for event in load_events()]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("event", load_events(), ids=lambda event: event["external_id"])
def test_data_file_entry_is_complete_and_consistent(event):
    assert set(event) == set(EVENT)
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", event["external_id"])
    for key in ("title", "organiser", "organiser_domain", "confirm_text", "description"):
        assert event[key].strip()

    page, apply = urlsplit(event["page_url"]), urlsplit(event["apply_url"])
    assert page.scheme == apply.scheme == "https"
    assert page.netloc and not page.query and not page.fragment
    assert "." in event["organiser_domain"] and "/" not in event["organiser_domain"]

    assert event["category"] in {"hackathon", "competition"}
    assert type(event["is_online"]) is bool and type(event["is_paid"]) is bool
    assert 1 <= event["team_min"] <= event["team_size"]
    assert event["eligibility"] and all(tag.strip() for tag in event["eligibility"])
    assert not is_eligible_experienced_only(event["eligibility"])

    starts, ends, closes = (
        datetime.fromisoformat(event[key])
        for key in ("starts_at", "ends_at", "registration_closes_at")
    )
    assert all(value.tzinfo is not None for value in (starts, ends, closes))
    assert starts < ends and closes <= ends
    checked = datetime.combine(date.fromisoformat(event["checked_at"]), datetime.min.time(), UTC)
    assert checked < closes <= checked + MAX_DEADLINE_HORIZON

    assert all(set(prize) == {"rank", "cash", "currency"} for prize in event["prizes"])
    assert all(prize["cash"] > 0 for prize in event["prizes"])


def test_speed_demon_prizes_are_the_cash_only():
    event = next(e for e in load_events() if e["external_id"] == "speed-demon-ii-2027")
    assert len(event["prizes"]) == 16
    assert sum(prize["cash"] for prize in event["prizes"]) == 2000
    assert merge_competition_signals(event, "hackathon")["prize_text"] == "$2,000"
    assert "18 or over" in event["description"]


@pytest.fixture
def db_source(engine):
    """A source row on an outer transaction: crawl_aggregator commits, nothing stays."""
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as session:
            source = models.Source(
                slug="test-isolation-curated-events",
                adapter_key="curated_events",
                type="aggregator",
                crawl_tier=32000,
                legal_status="ok",
            )
            session.add(source)
            session.commit()
            yield session, source
        transaction.rollback()


def test_two_crawls_make_one_listing_the_filters_can_find(db_source, make_adapter):
    session, source = db_source

    first = runner.crawl_aggregator(session, source, lambda: make_adapter([_event()]))
    assert (first["status"], first["new_opps"], first["errors"]) == ("success", 1, 0)
    second = runner.crawl_aggregator(session, source, lambda: make_adapter([_event()]))
    assert (second["status"], second["listings_found"], second["new_opps"]) == ("success", 1, 0)

    company = session.scalar(
        select(models.Company).where(models.Company.name == "Test Isolation Organiser")
    )
    ours = models.Opportunity.company_id == company.id
    opportunity = session.scalars(select(models.Opportunity).where(ours)).one()
    assert opportunity.primary_source == "curated_events"
    assert opportunity.closed_at is None
    assert opportunity.meta["prize_text"] == "$750"

    online_and_free = competition_filters(None, "free", None, None, ["online"], 50_000)
    assert session.scalar(select(func.count()).where(ours, *online_and_free)) == 1


def test_failed_check_neither_refreshes_nor_closes_the_listing(db_source, make_adapter):
    session, source = db_source
    runner.crawl_aggregator(session, source, lambda: make_adapter([_event()]))
    link = select(models.RawListing.opportunity_id).where(models.RawListing.source_id == source.id)
    opportunity = session.scalars(
        select(models.Opportunity).where(models.Opportunity.id.in_(link))
    ).one()
    opportunity.last_seen_at = seen_before = datetime(2026, 12, 20, tzinfo=UTC)
    session.commit()

    result = runner.crawl_aggregator(
        session, source, lambda: make_adapter([_event()], page=(404, ""))
    )

    assert (result["status"], result["coverage"]["status"]) == ("partial", "partial")
    session.refresh(opportunity)
    assert opportunity.last_seen_at == seen_before
    assert opportunity.closed_at is None


# Unstop listed Speed Demon II a day after we did, with a longer text that told
# readers to register on Unstop.
OUR_TEXT = "Test Race is a free online race in Python. Register on the organiser's own site."
UNSTOP_TEXT = "Test Race is an online race in JavaScript. " + "Register on Unstop first. " * 20


def _crawl_copy(session, source_key, text, *, version=1, changed_slugs=None):
    """Crawl another platform's listing of the same event."""
    source = session.scalar(
        select(models.Source).where(models.Source.slug == f"test-isolation-{source_key}")
    )
    if source is None:
        source = models.Source(
            slug=f"test-isolation-{source_key}",
            adapter_key=source_key,
            type="aggregator",
            crawl_tier=32000,
            legal_status="ok",
        )
        session.add(source)
        session.commit()
    url = f"https://{source_key}.example/test-race"
    raw = RawListing(
        source_slug=source_key,
        external_id="copy",
        source_url=url,
        content_hash=f"v{version}",
        raw_payload={"version": version},
    )

    class Adapter:
        def fetch(self):
            return [raw]

        def parse(self, _raw):
            return NormalizedListing(
                source_slug=source_key,
                external_id="copy",
                source_url=url,
                title="Test Race",
                company_name="Test Isolation Organiser",
                location="Online",
                is_remote=True,
                category="hackathon",
                description_raw=text,
                apply_url=url,
                deadline=datetime(2027, 1, 27, 15, tzinfo=UTC),
                deadline_confidence="explicit",
            )

        def health(self):
            return "ok"

    result = runner.crawl_aggregator(session, source, Adapter, changed_slugs=changed_slugs)
    assert (result["status"], result["errors"]) == ("success", 0)


def _only_listing(session) -> models.Opportunity:
    """The event's one listing, read back from the database."""
    session.expire_all()
    return session.scalars(
        select(models.Opportunity)
        .join(models.Company)
        .where(models.Company.name == "Test Isolation Organiser")
    ).one()


def _reader_fields(session) -> dict:
    listing = _only_listing(session)
    return {
        field: getattr(listing, field)
        for field in ("description_raw", "summary", "skills", "deadline", "apply_url")
    }


def test_a_longer_copy_on_another_platform_leaves_the_reviewed_listing_alone(
    db_source, make_adapter
):
    session, source = db_source
    runner.crawl_aggregator(session, source, lambda: make_adapter([_event(description=OUR_TEXT)]))
    ours = _reader_fields(session)
    assert (ours["description_raw"], ours["skills"]) == (OUR_TEXT, ["Python"])
    assert ours["summary"].startswith("Test Race is a free online race")

    changed: set[str] = set()
    _crawl_copy(session, "unstop", UNSTOP_TEXT, changed_slugs=changed)

    assert _reader_fields(session) == ours
    assert changed == set()
    links = select(func.count()).where(
        models.OpportunitySource.opportunity_id == _only_listing(session).id
    )
    assert session.scalar(links) == 2


def test_a_changed_entry_puts_the_reviewed_text_back_and_it_stays(db_source, make_adapter):
    session, source = db_source
    runner.crawl_aggregator(session, source, lambda: make_adapter([_event(description=OUR_TEXT)]))
    ours = _reader_fields(session)
    _crawl_copy(session, "unstop", UNSTOP_TEXT)
    # What the 29 December 2026 crawl left behind.
    listing = _only_listing(session)
    listing.description_raw = UNSTOP_TEXT
    listing.summary = "Test Race is an online race in JavaScript"
    listing.skills = ["JavaScript"]
    session.commit()

    changed: set[str] = set()
    checked_again = _event(description=OUR_TEXT, checked_at="2026-12-29")
    runner.crawl_aggregator(
        session, source, lambda: make_adapter([checked_again]), changed_slugs=changed
    )
    assert _reader_fields(session) == ours
    assert changed == {_only_listing(session).slug}

    _crawl_copy(session, "unstop", UNSTOP_TEXT)
    assert _reader_fields(session) == ours
    _crawl_copy(session, "unstop", UNSTOP_TEXT * 2, version=2)
    assert _reader_fields(session) == ours


def test_two_ordinary_platforms_still_keep_the_longer_text(db_source):
    session, _source = db_source
    _crawl_copy(session, "devpost", OUR_TEXT)
    _crawl_copy(session, "unstop", UNSTOP_TEXT)
    kept = _only_listing(session)
    assert (kept.primary_source, kept.skills) == ("devpost", ["JavaScript"])
    assert kept.description_raw == UNSTOP_TEXT.strip()

    # Not even the listing's own source may shorten it.
    _crawl_copy(session, "devpost", OUR_TEXT, version=2)
    assert _only_listing(session).description_raw == UNSTOP_TEXT.strip()
