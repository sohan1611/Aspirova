"""A listing's link must not carry line breaks into emails, or open another site."""

import pytest

from core.adapters import NormalizedListing, RawListing
from core.domains import http_url
from core.email_components import _http_url
from crawlers.devfolio import _apply_url

HIDDEN = [
    "https://jobs.example.com/1\nVerify your account: https://evil.example",
    "https://jobs.example.com/1\r\nX",
    "https://jobs.example.com/\x07a",
    "https://jobs.example.com/\x85a",
]


@pytest.mark.parametrize("url", HIDDEN)
@pytest.mark.parametrize("check", [http_url, _http_url])
def test_link_checks_refuse_hidden_characters(check, url):
    assert check(url) is None
    assert check("  https://jobs.example.com/1\n") == "https://jobs.example.com/1"


def test_a_listing_keeps_its_link_without_the_hidden_characters():
    listing = NormalizedListing(
        source_slug="lever",
        external_id="1",
        source_url="https://jobs.example.com/1\n",
        title="Intern",
        company_name="Example",
        description_raw="",
        apply_url="https://jobs.exa\nmple.com/1\tapply",
    )
    assert listing.apply_url == "https://jobs.example.com/1apply"
    assert listing.source_url == "https://jobs.example.com/1"
    raw = RawListing(
        source_slug="lever",
        external_id="1",
        source_url="https://jobs.example.com/1\r\n",
        content_hash="x",
        raw_payload={},
    )
    assert raw.source_url == "https://jobs.example.com/1"


def test_a_hidden_script_link_still_falls_back_to_the_source_page():
    listing = NormalizedListing(
        source_slug="lever",
        external_id="1",
        source_url="https://jobs.example.com/1",
        title="Intern",
        company_name="Example",
        description_raw="",
        apply_url="java\nscript:alert(1)",
    )
    assert listing.apply_url == "https://jobs.example.com/1"


@pytest.mark.parametrize("slug", ["evil.example/", "evil.example/?", "a.b", "a@b", "", " "])
def test_a_devfolio_name_cannot_point_to_another_site(slug):
    assert _apply_url({"slug": slug}) == ""


def test_a_normal_devfolio_name_still_works():
    assert _apply_url({"slug": "hack-2027"}) == "https://hack-2027.devfolio.co"
