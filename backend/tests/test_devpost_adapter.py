"""Unit tests for DevpostAdapter using a captured real API response."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from core.adapters import RawListing
from crawlers.common import content_hash
from crawlers.devpost import DevpostAdapter, official_deadline_from_page

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "devpost_sample.json"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _raw_listing_for(hackathon: dict) -> RawListing:
    return RawListing(
        source_slug="devpost",
        external_id=str(hackathon["id"]),
        source_url=hackathon["url"],
        content_hash=content_hash(hackathon),
        raw_payload=hackathon,
    )


@pytest.fixture
def adapter() -> DevpostAdapter:
    # Page fetches for exact cutoffs have their own tests below.
    return DevpostAdapter(deadline_pages=False)


def _end_of_eastern_day(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, 23, 59, 59, tzinfo=ZoneInfo("America/New_York")).astimezone(
        UTC
    )


@pytest.fixture
def fixture_payload() -> dict:
    return _load_fixture()


def test_adapter_identity_and_default_health(adapter: DevpostAdapter) -> None:
    assert adapter.source_slug == "devpost"
    assert adapter.requires_browser is False
    assert adapter.health() == "ok"


def test_fetch_returns_fixture_hackathons_without_network(
    adapter: DevpostAdapter,
    fixture_payload: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_params: list[dict] = []

    def fake_get(url: str, *, params: dict) -> httpx.Response:
        request_params.append(params)
        payload = fixture_payload if params["page"] == 1 else {"hackathons": [], "meta": {}}
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(adapter._client, "get", fake_get)

    raw_listings = adapter.fetch()

    assert len(raw_listings) == len(fixture_payload["hackathons"])
    assert {listing.external_id for listing in raw_listings} == {
        str(hackathon["id"]) for hackathon in fixture_payload["hackathons"]
    }
    assert request_params == [
        {"status[]": "open", "page": 1},
        {"status[]": "open", "page": 2},
    ]
    assert adapter.health() == "ok"


def test_fetch_malformed_listing_container_degrades_without_raising(
    adapter: DevpostAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get(url: str, *, params: dict) -> httpx.Response:
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, json={"meta": {}}, request=request)

    monkeypatch.setattr(adapter._client, "get", fake_get)

    assert adapter.fetch() == []
    assert adapter.health() == "degraded"


def test_parse_maps_hackathon_deadline_organizer_and_meta(
    adapter: DevpostAdapter, fixture_payload: dict
) -> None:
    hackathon = fixture_payload["hackathons"][0]
    normalized = adapter.parse(_raw_listing_for(hackathon))

    assert normalized.category == "hackathon"
    assert normalized.company_name == hackathon["organization_name"]
    assert normalized.company_domain is None
    assert normalized.apply_url == hackathon["url"]
    assert normalized.deadline == _end_of_eastern_day(2026, 8, 17)
    assert normalized.deadline_confidence == "explicit"
    assert normalized.meta == {
        "platform": "devpost",
        "organizer": hackathon["organization_name"],
        "prize": "$2,000,000",
        "themes": [theme["name"] for theme in hackathon["themes"]],
        "registrations_count": hackathon["registrations_count"],
        "mode": hackathon["displayed_location"]["location"],
        "dates": hackathon["submission_period_dates"],
        "deadline_precision": "day",
        "deadline_timezone": "America/New_York",
        "deadline_source_text": hackathon["submission_period_dates"],
    }


@pytest.mark.parametrize(
    ("date_value", "expected_deadline"),
    [
        ("Aug 17, 2026", _end_of_eastern_day(2026, 8, 17)),
        # Same-month ranges omit the deadline's month; 25 of 64 open
        # hackathons had no deadline on 2026-12-10 because of this.
        ("Dec 10 - 18, 2026", _end_of_eastern_day(2026, 12, 18)),
        ("Dec 01 - 31, 2026", _end_of_eastern_day(2026, 12, 31)),
        ("Dec 28, 2026 - Jan 05, 2027", _end_of_eastern_day(2027, 1, 5)),
        ("Nov 11 - Dec 11, 2026", _end_of_eastern_day(2026, 12, 11)),
        ("not a real date", None),
        (None, None),
    ],
)
def test_parse_handles_single_missing_and_weird_dates(
    adapter: DevpostAdapter,
    fixture_payload: dict,
    date_value: str | None,
    expected_deadline: datetime | None,
) -> None:
    hackathon = {
        **fixture_payload["hackathons"][0],
        "submission_period_dates": date_value,
    }

    normalized = adapter.parse(_raw_listing_for(hackathon))

    assert normalized.deadline == expected_deadline
    expected_confidence = "explicit" if expected_deadline is not None else "unknown"
    assert normalized.deadline_confidence == expected_confidence


def test_parse_keeps_near_future_devpost_deadline_explicit(
    adapter: DevpostAdapter,
    fixture_payload: dict,
) -> None:
    deadline = datetime.now(UTC) + timedelta(days=90)
    expected_deadline = _end_of_eastern_day(deadline.year, deadline.month, deadline.day)
    hackathon = {
        **fixture_payload["hackathons"][0],
        "submission_period_dates": deadline.strftime("%b %d, %Y"),
    }

    normalized = adapter.parse(_raw_listing_for(hackathon))

    assert normalized.deadline == expected_deadline
    assert normalized.deadline_confidence == "explicit"


def test_parse_marks_implausible_devpost_deadline_unknown(
    adapter: DevpostAdapter,
    fixture_payload: dict,
) -> None:
    hackathon = {
        **fixture_payload["hackathons"][0],
        "submission_period_dates": "Jan 01, 2059",
    }

    normalized = adapter.parse(_raw_listing_for(hackathon))

    assert normalized.deadline is None
    assert normalized.deadline_confidence == "unknown"


# Captured from relate.devpost.com on 2026-12-10: the API listed only
# "Nov 11 - Dec 11, 2026", which used to become 2026-12-11T00:00Z and hid the
# hackathon 26 hours before its real 9:00pm EST cutoff.
RELATE_PAGE = """
<div class="deadline justify-self-right mr-5 hide-for-small" data-date-info-tag
     data-iso-date="2026-12-11T21:00:00-05:00" >
  <span data-dates-text>Deadline: Dec 11, 2026 @ 6:00pm PST</span>
</div>
"""


def test_official_deadline_reads_the_page_cutoff_and_wording() -> None:
    assert official_deadline_from_page(RELATE_PAGE) == (
        "2026-12-11T21:00:00-05:00",
        "Deadline: Dec 11, 2026 @ 6:00pm PST",
    )
    assert official_deadline_from_page("<html><p>No dates</p></html>") is None


def _relate(**extra) -> dict:
    return {
        "id": 1,
        "title": "Relate by Neo4j Hackathon",
        "url": "https://relate.devpost.com/",
        "organization_name": "Neo4j",
        "submission_period_dates": "Nov 11 - Dec 11, 2026",
        **extra,
    }


def test_exact_page_cutoff_wins_and_is_never_before_the_stated_day(
    adapter: DevpostAdapter,
) -> None:
    normalized = adapter.parse(
        _raw_listing_for(
            _relate(
                official_deadline_iso="2026-12-11T21:00:00-05:00",
                official_deadline_text="Deadline: Dec 11, 2026 @ 6:00pm PST",
            )
        )
    )
    assert normalized.deadline == datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
    assert normalized.meta["deadline_precision"] == "minute"
    assert normalized.meta["deadline_timezone"] is None
    assert normalized.meta["deadline_source_text"] == "Deadline: Dec 11, 2026 @ 6:00pm PST"


def test_day_only_deadline_keeps_the_whole_eastern_day(adapter: DevpostAdapter) -> None:
    normalized = adapter.parse(_raw_listing_for(_relate()))
    # 23:59:59 EST on Dec 11 is after every real cutoff Devpost lists under Dec 11.
    assert normalized.deadline == datetime(2026, 12, 12, 4, 59, 59, tzinfo=UTC)
    assert normalized.meta["deadline_precision"] == "day"
    assert normalized.meta["deadline_timezone"] == "America/New_York"


@pytest.mark.parametrize("iso", ["2026-12-25T21:00:00-05:00", "2026-12-11T21:00:00", "garbage"])
def test_disagreeing_or_naive_page_cutoff_falls_back_to_the_stated_day(
    adapter: DevpostAdapter, iso: str
) -> None:
    normalized = adapter.parse(_raw_listing_for(_relate(official_deadline_iso=iso)))
    assert normalized.deadline == datetime(2026, 12, 12, 4, 59, 59, tzinfo=UTC)
    assert normalized.meta["deadline_precision"] == "day"


def test_fetch_attaches_page_cutoff_and_counts_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = DevpostAdapter(sleeper=lambda _seconds: None)
    api_page = {"hackathons": [_relate(), _relate(id=2, url="https://down.devpost.com/")]}
    requested: list[str] = []

    def fake_get(url: str, *, params: dict | None = None) -> httpx.Response:
        requested.append(url)
        request = httpx.Request("GET", url, params=params)
        if url == "https://devpost.com/api/hackathons":
            payload = api_page if params["page"] == 1 else {"hackathons": []}
            return httpx.Response(200, json=payload, request=request)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow:\n", request=request)
        if url == "https://relate.devpost.com/":
            return httpx.Response(200, text=RELATE_PAGE, request=request)
        return httpx.Response(503, text="down", request=request)

    monkeypatch.setattr(adapter._client, "get", fake_get)

    listings = adapter.fetch()

    by_id = {listing.external_id: listing.raw_payload for listing in listings}
    assert by_id["1"]["official_deadline_iso"] == "2026-12-11T21:00:00-05:00"
    assert "official_deadline_iso" not in by_id["2"]
    assert adapter.coverage()["details"]["deadline_pages"] == {"exact": 1, "day_only": 1}
    assert adapter.health() == "ok"


def test_robots_disallow_skips_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = DevpostAdapter(sleeper=lambda _seconds: None)
    pages: list[str] = []

    def fake_get(url: str, *, params: dict | None = None) -> httpx.Response:
        request = httpx.Request("GET", url, params=params)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n", request=request)
        pages.append(url)
        return httpx.Response(200, text=RELATE_PAGE, request=request)

    monkeypatch.setattr(adapter._client, "get", fake_get)
    assert adapter._official_deadline("https://relate.devpost.com/") is None
    assert pages == []
