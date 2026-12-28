"""A site we read decides neither how long the crawl waits nor whether it survives."""

import httpx
import pytest

from crawlers import runner
from crawlers.common import (
    build_listings,
    parse_epoch_or_iso_datetime,
    request_with_retries,
    retry_after_seconds,
)
from crawlers.devpost import _is_devpost_page
from crawlers.robots import RobotsCache


@pytest.mark.parametrize(
    ("asked", "calls", "waited"),
    [("3", 3, [3.0, 3.0]), ("120", 3, [120.0, 120.0]), ("86400", 1, []), ("1e300", 1, [])],
)
def test_a_long_retry_after_ends_the_request_instead_of_the_crawl(asked, calls, waited):
    seen, sleeps = [], []

    def request():
        seen.append(1)
        return httpx.Response(429, headers={"Retry-After": asked})

    fetched = request_with_retries(request, max_retries=2, sleeper=sleeps.append)

    assert (len(seen), sleeps) == (calls, waited)
    assert (fetched.response.status_code, fetched.terminal_reason) == (429, "http_429")


@pytest.mark.parametrize("asked", ["inf", "nan", "-inf"])
def test_a_retry_after_that_is_not_a_time_is_ignored(asked):
    assert retry_after_seconds(httpx.Response(429, headers={"Retry-After": asked})) is None


@pytest.mark.parametrize(
    ("rule", "decision"),
    [
        ("Crawl-delay: 10", "allowed"),
        ("Crawl-delay: 86400", "disallowed"),
        ("Request-rate: 1/3600", "disallowed"),
    ],
)
def test_a_site_asking_for_very_long_pauses_is_left_alone(rule, decision):
    robots = f"User-agent: *\n{rule}\nAllow: /\n"
    cache = RobotsCache(lambda _url: httpx.Response(200, text=robots))
    assert cache.decision("https://jobs.example/1") == decision


@pytest.mark.parametrize("value", [10**400, float("nan"), float("inf"), -(10**18), "9" * 40, "²"])
def test_an_impossible_date_is_unknown(value):
    assert parse_epoch_or_iso_datetime(value) is None


@pytest.mark.parametrize("error", [OverflowError, OSError, RecursionError, ValueError])
def test_one_unreadable_listing_does_not_lose_the_source(error):
    def build(item):
        if item == 2:
            raise error("bad")
        return item

    assert build_listings([1, 2, 3], build, source_slug="example") == [1, 3]


def test_a_listing_cannot_write_its_own_line_in_the_crawl_log():
    error = ValueError("Key (title)=(Intern\nTRUNCATED: ATS\r\n::error::x) exists")
    assert runner._describe(error) == (
        "ValueError: Key (title)=(Intern TRUNCATED: ATS ::error::x) exists"
    )
    assert len(runner._describe(ValueError("x" * 5000))) == 1000


@pytest.mark.parametrize(
    ("url", "ours"),
    [
        ("https://some-hack.devpost.com/", True),
        ("http://some-hack.devpost.com/", False),
        ("https://devpost.com.example.org/", False),
        ("https://some-hack.devpost.com@example.org/", False),
        ("https://127.0.0.1/", False),
        ("", False),
    ],
)
def test_only_devposts_own_pages_are_opened_for_a_deadline(url, ours):
    assert _is_devpost_page(url) is ours
