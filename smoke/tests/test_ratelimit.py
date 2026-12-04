"""Verify that the edge enforces the production request limit on demand."""

import pytest
from playwright.sync_api import Page

from conftest import blocked_response_details, require_unblocked_response


@pytest.mark.ratelimit
def test_rate_limit(page: Page, site_url: str) -> None:
    """Opt-in only. Blocks the runner IP for ~10 s. Never run on the schedule."""
    for count in range(1, 141):
        response = page.request.get(f"{site_url}/about?rl={count}", timeout=10_000)
        try:
            if response.status == 429:
                print(f"Rate limit reached after {count} requests")
                print(blocked_response_details(response))
                return
            require_unblocked_response(response)
        finally:
            response.dispose()

    pytest.fail("Expected HTTP 429 within 140 sequential GET requests to /about")
