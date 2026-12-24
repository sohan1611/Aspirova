"""CXS liveness branches using recorded public JSON and HTTP status mutations."""

import json
from pathlib import Path

import httpx
import pytest

from crawlers.workday import cxs_endpoints
from pipeline import liveness

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://nvidia.wd5.myworkdayjobs.com"
SITE = "NVIDIAExternalCareerSite"


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    from pipeline import liveness

    original = liveness.inspect_destination
    monkeypatch.setattr(
        liveness,
        "inspect_destination",
        lambda *args, **kwargs: original(*args, resolve=lambda *_: True, **kwargs),
    )


@pytest.fixture
def detail():
    return json.loads((FIXTURES / "workday_detail_sample.json").read_text(encoding="utf-8-sig"))


@pytest.mark.parametrize("locale", ["", "en-US/", "fr_FR/"])
def test_derive_cxs_urls_from_apply_url(detail, locale):
    path = detail["jobPostingInfo"]["externalUrl"].split(f"/{SITE}", 1)[1]
    apply_url = f"{BASE}/{locale}{SITE}{path}?source=github#apply"
    assert cxs_endpoints(apply_url) == (
        f"{BASE}/wday/cxs/nvidia/{SITE}/jobs",
        f"{BASE}/wday/cxs/nvidia/{SITE}{path}",
    )


@pytest.mark.parametrize(
    "detail_status,control_status,expected",
    [
        (200, None, "alive"),
        (404, None, "closed"),
        (410, None, "closed"),
        (403, 200, "inconclusive"),
        (403, 403, "inconclusive"),
        (403, 404, "inconclusive"),
        (403, 503, "inconclusive"),
        (403, "timeout", "inconclusive"),
        ("timeout", None, "inconclusive"),
        (302, None, "inconclusive"),
        (429, None, "inconclusive"),
        (500, None, "inconclusive"),
    ],
)
def test_workday_liveness_uses_detail_status_and_control(
    detail, monkeypatch, detail_status, control_status, expected
):
    requests = []
    monkeypatch.setattr(liveness, "sleep", lambda _delay: None)

    def respond(request):
        requests.append(request)
        # A generic page GET would return an alive SPA and fail the closed cases.
        assert "/wday/cxs/" in request.url.path
        status = control_status if request.method == "POST" else detail_status
        if status == "timeout":
            raise httpx.ReadTimeout("fixture timeout", request=request)
        return httpx.Response(status, json=detail, headers={"Retry-After": "0"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        status = liveness.fetch_url_liveness_status(detail["jobPostingInfo"]["externalUrl"], client)
    assert status == expected
    assert not any(request.method == "POST" for request in requests)
    assert all(request.headers["User-Agent"] == liveness.USER_AGENT for request in requests)


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE}/",
        f"{BASE}/en-US/",
        f"{BASE}/{SITE}/careers",
        "https://[broken",
    ],
)
def test_invalid_workday_paths_are_inconclusive_without_html_fetch(url, monkeypatch):
    def respond(_request):
        raise AssertionError("invalid Workday URL must not fall back to the SPA")

    monkeypatch.setattr(liveness, "sleep", lambda _delay: None)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert liveness.fetch_url_liveness_status(url, client) == "inconclusive"


@pytest.mark.parametrize("login_evidence", [False, True])
def test_workday_cxs_403_requires_login_evidence(detail, monkeypatch, login_evidence):
    monkeypatch.setattr(liveness, "sleep", lambda _: None)

    def respond(request):
        assert "/wday/cxs/" in request.url.path
        headers = {"location": "https://sso.example.com/"} if login_evidence else {}
        return httpx.Response(403, headers=headers, text="Access denied")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        observation = liveness.fetch_destination_observation(
            detail["jobPostingInfo"]["externalUrl"], client
        )
    assert observation["status"] == ("sign_in_required" if login_evidence else "unknown")
    assert observation["warnings"] == (["login_wall"] if login_evidence else ["blocked_403"])
    assert liveness.observation_liveness(observation) == "inconclusive"


def test_direct_liveness_uses_the_old_posting_url_after_an_ats_move():
    old_url = "https://boards.greenhouse.io/old-employer/jobs/123"

    def respond(request):
        assert str(request.url) == old_url
        return httpx.Response(410)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        observation = liveness.fetch_destination_observation(
            old_url, client, allowed_board=("ashby", "new-employer")
        )
    assert liveness.observation_liveness(observation) == "closed"


@pytest.mark.parametrize("seconds,retries", [(2, False), (6, True)])
def test_scheduler_retries_a_site_after_employer_only_cooldown(monkeypatch, seconds, retries):
    now = 10.0
    sleeps = []

    def sleep(delay):
        nonlocal now
        sleeps.append(delay)
        now += delay

    monkeypatch.setattr(liveness, "monotonic", lambda: now)
    monkeypatch.setattr(liveness, "sleep", sleep)
    deadline = now + seconds
    workday = liveness.WorkdayLivenessChecker(deadline)
    sites = (
        liveness.LivenessCandidate(1, f"{BASE}/First/job/1"),
        liveness.LivenessCandidate(2, f"{BASE}/Second/job/2"),
        liveness.LivenessCandidate(3, "https://other.wd5.myworkdayjobs.com/Careers/job/3"),
    )
    requested = []

    def check(candidate):
        if workday.blocked(candidate.apply_url):
            return [liveness._skip(candidate, liveness.NOT_ATTEMPTED_CIRCUIT)]
        requested.append(candidate.id)
        if candidate.id == 1:
            workday.pacing.record(
                "nvidia.wd5.myworkdayjobs.com",
                "wd5",
                httpx.Response(429, headers={"Retry-After": "3"}),
                now,
            )
        return [(candidate, "inconclusive", None)]

    batches = list(
        liveness._checked_batches(
            list(sites),
            checker=check,
            concurrency=1,
            batch_size=3,
            deadline=deadline,
            cooldown_until=workday.cooldown_until,
            employer_retry_at=workday.employer_retry_at,
        )
    )
    assert requested == ([1, 3, 2] if retries else [1, 3])
    assert sleeps == ([3] if retries else [])
    assert sum(len(batch) for batch in batches) == len(sites)
