"""Unit tests for SmartRecruitersAdapter against captured real payloads.
No network access required - fetch() uses stubbed responses.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.adapters import RawListing
from crawlers.coverage import coverage_from_adapter
from crawlers.smartrecruiters import (
    SmartRecruitersAdapter,
    _content_hash,
    _extract_text,
)
from core.normalize import classify_category

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "smartrecruiters_sample.json"


class StubResponse:
    status_code = 200

    def __init__(self, payload: Any = None, *, json_error: bool = False) -> None:
        self._payload = payload
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error:
            raise ValueError("invalid JSON")
        return self._payload


def _load_fixture_postings() -> list[dict]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["postings"]


def _raw_listing_for(posting: dict) -> RawListing:
    return RawListing(
        source_slug="smartrecruiters",
        external_id=str(posting["id"]),
        source_url=posting.get("postingUrl") or posting["applyUrl"],
        content_hash=_content_hash(posting),
        raw_payload=posting,
    )


def _posting_for(postings: list[dict], identifier: str) -> dict:
    return next(posting for posting in postings if posting["company"]["identifier"] == identifier)


def _section_texts(posting: dict) -> list[str]:
    sections = posting["jobAd"]["sections"]
    names = [
        "companyDescription",
        "jobDescription",
        "qualifications",
        "additionalInformation",
    ]
    return [
        text
        for text in (_extract_text(sections[name].get("text")).strip() for name in names)
        if text
    ]


@pytest.fixture
def fixture_postings() -> list[dict]:
    return _load_fixture_postings()


def test_adapter_identity() -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")

    assert adapter.source_slug == "smartrecruiters"
    assert adapter.requires_browser is False


def test_health_defaults_to_ok_before_any_fetch() -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")

    assert adapter.health() == "ok"


def test_fetch_marks_broken_for_error_object_without_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    monkeypatch.setattr(
        adapter._client,
        "get",
        lambda _url, **_kwargs: StubResponse({"error": "unknown"}),
    )

    assert adapter.fetch() == []
    assert adapter.health() == "broken"


def test_fetch_accepts_empty_content_container(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    monkeypatch.setattr(
        adapter._client,
        "get",
        lambda _url, **_kwargs: StubResponse({"content": [], "totalFound": 0}),
    )

    assert adapter.fetch() == []
    assert adapter.health() == "ok"


def test_fetch_parses_fixture_posting_and_marks_board_healthy(
    fixture_postings: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    posting = _posting_for(fixture_postings, "Wise")

    def fake_get(url: str, **_kwargs: Any) -> StubResponse:
        if url.endswith("/postings"):
            return StubResponse({"content": [{"id": posting["id"]}], "totalFound": 1})
        return StubResponse(posting)

    monkeypatch.setattr(adapter._client, "get", fake_get)

    listings = adapter.fetch()

    assert adapter.health() == "ok"
    assert [listing.external_id for listing in listings] == [str(posting["id"])]
    assert listings[0].raw_payload == posting


def test_fetch_marks_broken_for_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    monkeypatch.setattr(
        adapter._client,
        "get",
        lambda _url, **_kwargs: StubResponse(json_error=True),
    )

    assert adapter.fetch() == []
    assert adapter.health() == "broken"


@pytest.mark.parametrize("second_page", [[{"id": "0"}], [None], [{}]])
def test_incomplete_inventory_keeps_only_unique_postings(monkeypatch, second_page):
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    first_page = [{"id": str(i)} for i in range(100)]
    offsets = []

    def get(url, *, params=None):
        if params is None:
            return StubResponse({"id": url.rsplit("/", 1)[-1], "postingUrl": url})
        offset = params["offset"]
        offsets.append(offset)
        return StubResponse(
            {"content": first_page if offset == 0 else second_page, "totalFound": 101}
        )

    monkeypatch.setattr(adapter._client, "get", get)
    listings = adapter.fetch()
    coverage = coverage_from_adapter(
        adapter, adapter.source_slug, len(listings), health=adapter.health()
    )
    assert offsets == [0, 100]
    assert [row.external_id for row in listings] == [posting["id"] for posting in first_page]
    assert adapter.last_board_state == "error"
    assert adapter.health() == "degraded"
    assert coverage["status"] == "partial"


@pytest.mark.parametrize(
    ("status_code", "expected_health"),
    [(404, "broken"), (500, "degraded")],
)
def test_fetch_preserves_primary_endpoint_http_failure_health(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected_health: str,
) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    response = StubResponse({"content": []})
    response.status_code = status_code
    monkeypatch.setattr(adapter._client, "get", lambda _url, **_kwargs: response)

    assert adapter.fetch() == []
    assert adapter.health() == expected_health


def test_fetch_preserves_primary_endpoint_request_error_as_degraded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")

    def raise_request_error(_url: str, **_kwargs: Any) -> StubResponse:
        raise httpx.RequestError("network unavailable")

    monkeypatch.setattr(adapter._client, "get", raise_request_error)

    assert adapter.fetch() == []
    assert adapter.health() == "degraded"


def test_parse_maps_identity_fields(fixture_postings: list[dict]) -> None:
    posting = _posting_for(fixture_postings, "Wise")
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    normalized = adapter.parse(_raw_listing_for(posting))

    assert normalized.source_slug == "smartrecruiters"
    assert normalized.title == posting["name"]
    assert normalized.company_name == "Wise"
    assert normalized.apply_url == posting["postingUrl"]
    assert normalized.external_id == str(posting["id"])
    assert normalized.deadline is None
    assert normalized.deadline_confidence == "unknown"


def test_parse_strips_html_and_joins_multiple_sections(
    fixture_postings: list[dict],
) -> None:
    posting = _posting_for(fixture_postings, "Wise")
    adapter = SmartRecruitersAdapter(board_token="Wise", company_name="Wise")
    normalized = adapter.parse(_raw_listing_for(posting))
    section_texts = _section_texts(posting)

    assert normalized.description_raw
    assert "<" not in normalized.description_raw
    assert "&lt;" not in normalized.description_raw
    assert len(section_texts) >= 2
    assert section_texts[0][:40] in normalized.description_raw
    assert section_texts[1][:40] in normalized.description_raw


@pytest.mark.parametrize(
    ("identifier", "company_name", "expected_remote"),
    [
        ("Wise", "Wise", False),
        ("WesternDigital", "Western Digital", True),
        ("Visa", "Visa", False),
    ],
)
def test_parse_remote_flag(
    fixture_postings: list[dict],
    identifier: str,
    company_name: str,
    expected_remote: bool,
) -> None:
    posting = _posting_for(fixture_postings, identifier)
    adapter = SmartRecruitersAdapter(
        board_token=identifier,
        company_name=company_name,
    )
    normalized = adapter.parse(_raw_listing_for(posting))

    assert normalized.is_remote is expected_remote


def test_parse_category_uses_shared_classifier(fixture_postings: list[dict]) -> None:
    for posting in fixture_postings:
        adapter = SmartRecruitersAdapter(
            board_token=posting["company"]["identifier"],
            company_name=posting["company"]["name"],
        )
        normalized = adapter.parse(_raw_listing_for(posting))

        assert normalized.category == classify_category(posting["name"])


def test_parse_cleans_comma_segments_from_location(
    fixture_postings: list[dict],
) -> None:
    for posting in fixture_postings:
        adapter = SmartRecruitersAdapter(
            board_token=posting["company"]["identifier"],
            company_name=posting["company"]["name"],
        )
        normalized = adapter.parse(_raw_listing_for(posting))

        assert normalized.location
        assert ", ," not in normalized.location
        assert all(part.strip() for part in normalized.location.split(","))


def test_parse_released_date_to_timezone_aware_datetime(
    fixture_postings: list[dict],
) -> None:
    posting = _posting_for(fixture_postings, "WesternDigital")
    adapter = SmartRecruitersAdapter(
        board_token="WesternDigital",
        company_name="Western Digital",
    )
    normalized = adapter.parse(_raw_listing_for(posting))

    assert normalized.posted_at is not None
    assert normalized.posted_at.tzinfo is not None
    assert normalized.posted_at.utcoffset() is not None
