"""Check the deployed build and home HTML before the browser canaries."""

import os
import time
import warnings
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import Error, Page

from conftest import require_unblocked_response, site_headers

RELEASE_HEADER = "x-aspirova-release"


@pytest.fixture
def expected_sha() -> str:
    value = os.environ.get("SMOKE_EXPECTED_SHA", "")
    if not value:
        pytest.skip("SMOKE_EXPECTED_SHA is unset; no release SHA to verify")
    return value


def test_release_stamp(expected_sha: str, page: Page, site_url: str) -> None:
    # Not /robots.txt: Cloudflare's managed robots.txt rewrites that response.
    probes = (("HEAD", "/about"), ("GET", "/"))
    deadline = time.monotonic() + 8 * 60
    observed: dict[str, str] = {}
    request_errors: dict[str, str] = {}

    while (started := time.monotonic()) < deadline:
        nonce = uuid4().hex
        matches = 0
        for method, path in probes:
            remaining_ms = int((deadline - time.monotonic()) * 1_000)
            if remaining_ms <= 0:
                break
            url = f"{site_url}{path}?smoke_release={nonce}"
            label = f"{method} {path}"
            headers = site_headers(url)
            try:
                response = page.request.fetch(
                    url,
                    method=method,
                    headers=headers,
                    timeout=min(10_000, remaining_ms),
                )
            except Error as error:
                details = str(error)
                for value in headers.values():
                    details = details.replace(value, "[redacted]")
                request_errors[label] = details
                continue
            try:
                require_unblocked_response(response)
                release = response.headers.get(RELEASE_HEADER)
                observed[label] = (
                    f"HTTP {response.status}, X-Aspirova-Release={release!r}"
                )
                request_errors.pop(label, None)
                if response.status == 200 and release == expected_sha:
                    matches += 1
            finally:
                response.dispose()

        if matches == len(probes):
            return
        time.sleep(max(0, min(started + 20, deadline) - time.monotonic()))

    pytest.fail(
        f"Expected X-Aspirova-Release={expected_sha!r} on both probes within 8 minutes."
        f" Last HTTP observations: {observed}. Latest probe errors: {request_errors}"
    )


def test_observed_release(
    page: Page, site_url: str, api_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    about = f"{site_url}/about?smoke_release={uuid4().hex}"
    probes = (
        ("Frontend", "HEAD", about, site_headers(about), "SMOKE_FRONTEND_HEAD"),
        ("API", "GET", f"{api_url}/health", {}, "SMOKE_BACKEND_HEAD"),
    )
    lines = ["## Observed production releases", ""]
    failures = []
    drift = []
    for service, method, url, headers, head_var in probes:
        try:
            response = page.request.fetch(
                url, method=method, headers=headers, timeout=10_000, max_redirects=0
            )
        except Error as error:
            lines.append(f"- {service} · request failed ({type(error).__name__})")
            failures.append(f"{service} release could not be read")
            continue
        try:
            release = response.headers.get(RELEASE_HEADER, "").strip()
            lines.append(
                f"- {service} · `{release or 'missing'}` (HTTP {response.status})"
            )
        finally:
            response.dispose()
        if not release or release == "dev":
            failures.append(f"{service} returned an invalid release stamp: {release!r}")
        elif (head := os.environ.get(head_var)) and release != head:
            drift.append(f"{service} serves {release}, expected {head}")

    lines.extend(f"- Drift · {message}" for message in drift)
    summary = "\n".join(lines) + "\n"
    with capsys.disabled():
        print(summary, end="")
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a", encoding="utf-8") as output:
            output.write(summary)

    if drift:
        if os.environ.get("SMOKE_DRIFT_IS_ERROR") == "1":
            failures.extend(drift)
        else:
            warnings.warn(pytest.PytestWarning("; ".join(drift)), stacklevel=1)
    if failures:
        pytest.fail("; ".join(failures), pytrace=False)


def test_home_html_has_no_name_helper(page: Page, site_url: str) -> None:
    url = f"{site_url}/"
    response = page.request.get(url, headers=site_headers(url), timeout=60_000)
    try:
        require_unblocked_response(response)
        assert response.status == 200, f"{url} returned {response.status}, expected 200"
        html = response.text()
    finally:
        response.dispose()

    position = html.find("__name(")
    if position != -1:
        snippet = html[max(position - 60, 0) : position + 80]
        pytest.fail(f"Home HTML contains the __name( helper near {snippet!r}")
