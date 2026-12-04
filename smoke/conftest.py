"""Isolated anonymous contexts, read-only networking, and failure evidence."""

import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

import pytest
from playwright.sync_api import (
    APIResponse,
    Browser,
    Error,
    Page,
    Response,
    Route,
    expect,
    sync_playwright,
)

ARTIFACTS = Path(__file__).parent / "artifacts"
DIAGNOSTIC_HEADERS = (
    "server",
    "cf-ray",
    "cf-mitigated",
    "retry-after",
    "content-type",
    "x-opennext",
    "x-aspirova-release",
)


@dataclass
class Diagnostics:
    page: Page | None = None
    console: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)


DIAGNOSTICS = pytest.StashKey[Diagnostics]()

# Cloudflare's "Challenge cloud-hosted scrapers" rule challenges some GitHub runners
# (their egress can be AWS). The zone skips that rule for this header when it carries
# the SMOKE_BYPASS_TOKEN secret. Only the site's own origin ever receives it.
BYPASS_HEADER = "x-aspirova-smoke"


def site_headers(url: str) -> dict[str, str]:
    token = os.environ.get("SMOKE_BYPASS_TOKEN", "")
    site = os.environ.get("SMOKE_SITE_URL", "https://www.aspirova.org").rstrip("/")
    if token and (url == site or url.startswith((f"{site}/", f"{site}?"))):
        return {BYPASS_HEADER: token}
    return {}


def blocked_response_details(response: APIResponse | Response) -> str:
    headers = response.headers
    header_details = ", ".join(
        f"{name}={headers.get(name)!r}" for name in DIAGNOSTIC_HEADERS
    )
    try:
        body = response.body().decode("utf-8", errors="replace")[:300]
    except Error as error:
        body = f"<unavailable: {error}>"
    return f"HTTP {response.status} {response.url}\n{header_details}\nBody: {body!r}"


def require_unblocked_response(response: APIResponse | Response) -> None:
    if response.status in (403, 429):
        # Fail even inside checks that catch ordinary exceptions to poll or retry.
        pytest.fail(blocked_response_details(response), pytrace=False)


def _save_failure(item: pytest.Item, failure: str) -> None:
    diagnostics = item.stash.get(DIAGNOSTICS, Diagnostics())
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^a-zA-Z0-9_.-]+", "-", item.nodeid)[-180:]
    screenshot = ARTIFACTS / f"{name}.png"
    messages = [*diagnostics.console, f"FAILURE: {failure}"]
    page = diagnostics.page
    if page is not None and not page.is_closed():
        try:
            if page.url == "about:blank":
                # HTTP-only failures still get useful screenshots, without a visit.
                page.set_content(f"<pre>{escape(chr(10).join(messages))}</pre>")
            page.screenshot(path=str(screenshot), full_page=True, timeout=10_000)
        except Exception as error:
            messages.append(f"Screenshot capture failed: {error}")
    elif not screenshot.exists():
        messages.append("Screenshot unavailable: browser/page setup did not finish.")
    (ARTIFACTS / f"{name}-console.log").write_text(
        "\n".join(messages) + "\n", encoding="utf-8"
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Iterator[None]:
    outcome = yield
    report = outcome.get_result()
    if report.failed:
        _save_failure(item, str(report.longrepr))


@pytest.fixture(scope="session")
def site_url() -> str:
    return os.environ.get("SMOKE_SITE_URL", "https://www.aspirova.org").rstrip("/")


@pytest.fixture(scope="session")
def api_url() -> str:
    return os.environ.get("SMOKE_API_URL", "https://aspirova-api.onrender.com").rstrip(
        "/"
    )


@pytest.fixture(scope="session")
def pace_navigation() -> Callable[[], None]:
    interval = float(os.environ.get("SMOKE_PAGE_INTERVAL_SECONDS", "4"))
    previous_start: float | None = None

    def wait() -> None:
        nonlocal previous_start
        if previous_start is not None:
            time.sleep(max(0, previous_start + interval - time.monotonic()))
        previous_start = time.monotonic()

    return wait


@pytest.fixture
def visit(
    page: Page, site_url: str, pace_navigation: Callable[[], None]
) -> Callable[[str], None]:
    def navigate(path: str) -> None:
        url = f"{site_url}{path}"
        pace_navigation()
        response = page.goto(url, wait_until="load")
        assert response is not None, f"{url} must return 200; got no response"
        require_unblocked_response(response)
        assert response.status == 200, f"{url} returned {response.status}, expected 200"
        # No banner exists in the current frontend. If one appears, decline only.
        decline = page.get_by_role(
            "button", name=re.compile(r"^(Reject all|Decline non-essential)$", re.I)
        )
        if decline.count() == 1 and decline.is_visible():
            decline.click()

    return navigate


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    expect.set_options(timeout=15_000)
    with sync_playwright() as playwright:
        # SMOKE_BROWSER_CHANNEL=chrome uses an installed Chrome (handy on Windows
        # machines whose policy blocks Playwright's bundled Chromium).
        browser = playwright.chromium.launch(
            channel=os.environ.get("SMOKE_BROWSER_CHANNEL") or None
        )
        yield browser
        browser.close()


@pytest.fixture
def viewport(request: pytest.FixtureRequest) -> dict[str, int]:
    # HTTP-only checks run once; page checks explicitly parameterize this fixture.
    return getattr(request, "param", {"width": 1280, "height": 800})


@pytest.fixture
def diagnostics(request: pytest.FixtureRequest) -> Diagnostics:
    value = Diagnostics()
    request.node.stash[DIAGNOSTICS] = value
    return value


@pytest.fixture
def page(
    browser: Browser, viewport: dict[str, int], diagnostics: Diagnostics
) -> Iterator[Page]:
    # Never load a saved storage state, a persistent profile, or authentication.
    context = browser.new_context(
        viewport=viewport,
        locale="en-IN",
        timezone_id="Asia/Kolkata",
        service_workers="block",
    )

    def read_only(route: Route) -> None:
        request = route.request
        headers = request.headers
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            diagnostics.console.append(
                f"BLOCKED write request: {request.method} {request.url}"
            )
            route.abort()
        elif (
            headers.get("next-router-prefetch") == "1"
            or "prefetch" in headers.get("purpose", "").lower()
            or "prefetch" in headers.get("sec-purpose", "").lower()
        ):
            route.abort()
        elif extra := site_headers(request.url):
            route.continue_(headers={**headers, **extra})
        else:
            route.continue_()

    context.route("**/*", read_only)
    page = context.new_page()
    diagnostics.page = page
    page.set_default_timeout(15_000)
    page.set_default_navigation_timeout(60_000)
    page.on(
        "console",
        lambda message: diagnostics.console.append(f"{message.type}: {message.text}"),
    )

    def record_page_error(error: Exception) -> None:
        diagnostics.page_errors.append(str(error))
        diagnostics.console.append(f"PAGEERROR: {error}")

    page.on("pageerror", record_page_error)
    try:
        yield page
    finally:
        context.close()
