"""Workday positive-list coverage, block skips and defensible reopens."""

import json
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from core import models
from core.freshness import last_verified
from pipeline import liveness, liveness_db
from pipeline.ingest import _listing_meta
from scripts import check_listing_liveness as cli, liveness_reopens


@pytest.fixture
def session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(connection) as session:
            yield session
        transaction.rollback()


def listing(source, url, now, *, age=9, closed=False):
    return models.Opportunity(
        slug=uuid4().hex,
        title="Software Engineer Intern",
        category="job",
        primary_source=source,
        status="active",
        apply_url=url,
        first_seen_at=now - timedelta(days=100),
        last_seen_at=now - timedelta(days=age),
        closed_at=now - timedelta(days=1) if closed else None,
        meta={"closed_reason": "rolling_window_ttl"} if closed else {},
    )


def mock_http(monkeypatch, respond):
    client = httpx.Client
    inspect = liveness.inspect_destination
    monkeypatch.setattr(
        liveness, "inspect_destination", lambda *a, **k: inspect(*a, resolve=lambda *_: True, **k)
    )
    monkeypatch.setattr(liveness, "public_dns", lambda *_: True)
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    monkeypatch.setattr(
        liveness, "public_client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw)
    )


def test_cxs_list_and_exact_title_verify_only_matching_paths(session, monkeypatch):
    now = datetime.now(timezone.utc)
    base = "https://board.wd5.myworkdayjobs.com/en-US"
    rows = [
        listing("workday", f"{base}/Careers/job/{name}", now)
        for name in ("first_R1", "second_R2", "title_only_R5", "absent_R3")
    ] + [listing("workday", f"{base}/OtherSite/job/{name}", now) for name in ("first_R1", "R4")]
    session.add_all(rows)
    session.flush()
    original_facts = [row.destination_facts for row in rows]
    calls = []

    def respond(request):
        query = json.loads(request.content)
        offset = query["offset"]
        term = query["searchText"]
        assert request.method == "POST" and query["limit"] == 20
        calls.append((request.url.path, term, offset))
        if "/OtherSite/" in request.url.path:
            assert term == "intern"
            return httpx.Response(404)

        def posting(path):
            return {"externalPath": f"/job/{path}", "title": "Software Engineer Intern"}

        if term == "Software Engineer Intern":
            assert offset == 0
            jobs = [
                posting("title_only_R5"),
                {**posting("wrong-identity_R3"), "bulletFields": ["R3"]},
            ]
            jobs += [posting(f"other_title_result_{i}") for i in range(18)]
            return httpx.Response(
                200,
                json={"total": 60, "jobPostings": jobs},
            )
        assert term == "intern"
        if offset == 0:
            jobs = [posting("first_R1"), posting("wrong-identity_R3")]
            jobs += [posting(f"irrelevant_{i}") for i in range(18)]
            return httpx.Response(200, json={"total": 22, "jobPostings": jobs})
        return httpx.Response(200, json={"total": 0, "jobPostings": [posting("second_R2")]})

    mock_http(monkeypatch, respond)
    result = liveness.check_listing_liveness(
        session, apply=True, freshness_mode=True, now=now, commit_each_batch=False
    )
    session.expire_all()
    assert calls == [
        ("/wday/cxs/board/Careers/jobs", "intern", 0),
        ("/wday/cxs/board/Careers/jobs", "intern", 20),
        ("/wday/cxs/board/Careers/jobs", "Software Engineer Intern", 0),
        ("/wday/cxs/board/OtherSite/jobs", "intern", 0),
    ]
    assert (result.scanned, result.alive, result.closed, result.reopened, result.skipped) == (
        3,
        3,
        0,
        0,
        3,
    )
    assert result.workday_list == {
        "requests": 4,
        "pages": 3,
        "verified": 3,
        "404": 1,
        "exact_title_requests": 1,
        "exact_title_verified": 1,
        "list_absent": 1,
    }
    assert result.by_source["workday"].reasons == {"list_absent": 1, "list_partial": 2}
    for row in rows[:3]:
        assert last_verified(row) >= now
        assert row.destination_facts["observation"]["evidence"] == "workday_cxs_list"
    for row, initial in zip(rows[3:], original_facts[3:]):
        assert last_verified(row) == row.last_seen_at
        assert row.destination_facts == initial and row.closed_at is None
        # Asking a board is remembered; it is not a check of these listings.
        assert set(row.meta) <= {liveness_db.WORKDAY_BOARD_CONTACTED_AT}


def test_exact_title_rate_limit_defers_employer_without_marking_absent(monkeypatch):
    host = "title-board.wd5.myworkdayjobs.com"
    endpoint = f"https://{host}/wday/cxs/title-board/Careers/jobs"
    candidates = [
        liveness.LivenessCandidate(
            index, f"https://{host}/Careers/job/R{index}", title=f"Engineering Intern {index}"
        )
        for index in range(2)
    ]
    terms = []

    def respond(request):
        query = json.loads(request.content)
        assert query["offset"] == 0
        terms.append(query["searchText"])
        if terms[-1] == "intern":
            return httpx.Response(200, json={"total": 0, "jobPostings": []})
        return httpx.Response(429, headers={"Retry-After": "81"})

    monkeypatch.setattr(liveness, "public_dns", lambda *_: True)
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    monkeypatch.setattr(liveness, "monotonic", lambda: 0.0)
    checker = liveness.WorkdayLivenessChecker()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        checks, counts = checker.sweep(client, endpoint, candidates)
    assert terms == ["intern", "Engineering Intern 0"]
    assert "wd5" not in checker.cooldown_until
    assert checker.pacing.tenant_until[host] == 81.0
    assert counts == {"requests": 2, "pages": 1, "exact_title_requests": 1, "429": 1, "verified": 0}
    assert checks == [
        (candidate, "skipped", {"failure_reason": "list_partial"}) for candidate in candidates
    ]


def test_exact_title_reuses_identical_first_page_and_does_not_search_blank_titles(monkeypatch):
    host = "title-board.wd5.myworkdayjobs.com"
    endpoint = f"https://{host}/wday/cxs/title-board/Careers/jobs"
    candidates = [
        liveness.LivenessCandidate(index, f"https://{host}/Careers/job/R{index}", title=title)
        for index, title in enumerate(("intern", "", " "))
    ]
    queries = []

    def respond(request):
        queries.append(json.loads(request.content)["searchText"])
        return httpx.Response(200, json={"total": 0, "jobPostings": []})

    monkeypatch.setattr(liveness, "public_dns", lambda *_: True)
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        checks, counts = liveness.WorkdayLivenessChecker().sweep(client, endpoint, candidates)
    assert queries == ["intern"]
    assert counts == {"requests": 1, "pages": 1, "verified": 0, "list_absent": 1}
    assert [observation["failure_reason"] for _, _, observation in checks] == [
        "list_absent",
        "list_unmatched",
        "list_unmatched",
    ]


@pytest.fixture
def exact_title_page():
    title = "Software & Data Intern - Bangalore"
    return {
        "total": 3,
        "jobPostings": [
            {
                "title": title.lower(),
                "externalPath": "/job/Bengaluru/Ingénieur_R17",
                "bulletFields": ["R17"],
            },
            {
                "title": title,
                "externalPath": "/job/Bengaluru/Old-title_R18",
                "bulletFields": ["R18"],
            },
            {
                "title": title,
                "externalPath": "/job/Bengaluru/Engineering_R190",
                "bulletFields": ["R19"],
            },
        ],
    }


def test_exact_title_reuses_search_terms_but_verifies_posting_identity(
    monkeypatch, exact_title_page
):
    base = "https://fixture.wd5.myworkdayjobs.com"
    endpoint = f"{base}/wday/cxs/fixture/Careers/jobs"
    postings = ("Ing%C3%A9nieur_R17/", "New-title_R18", "Engineering_R19")
    candidates = [
        liveness.LivenessCandidate(
            i,
            f"{base}/en-US/Careers/job/Bengaluru/{posting}?source=feed",
            title="  Software  &amp; Data Intern  - Bangalore  ",
        )
        for i, posting in enumerate(postings)
    ]
    queries = []

    def respond(request):
        assert request.method == "POST" and str(request.url) == endpoint
        queries.append(json.loads(request.content))
        page = exact_title_page if len(queries) == 2 else {"total": 0, "jobPostings": []}
        return httpx.Response(200, json=page)

    monkeypatch.setattr(liveness, "public_dns", lambda *_: True)
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        checks, counts = liveness.WorkdayLivenessChecker().sweep(client, endpoint, candidates)
    assert queries == [
        {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term}
        for term in ("intern", "Software & Data Intern - Bangalore")
    ]
    assert [(row.id, status) for row, status, _ in checks] == [
        (0, "alive"),
        (1, "skipped"),
        (2, "skipped"),
    ]
    assert counts["exact_title_verified"] == 1 and counts["list_absent"] == 2


def test_list_page_cap_covers_exact_titles_and_all_sites_of_tenant(monkeypatch):
    requests = []
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    monkeypatch.setattr(liveness, "public_dns", lambda *_: True)

    def respond(request):
        requests.append((request.url.host, json.loads(request.content)["searchText"]))
        return httpx.Response(200, json={"total": 0, "jobPostings": []})

    checker = liveness.WorkdayLivenessChecker()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        for tenant, site in (("large", "First"), ("large", "Second"), ("small", "First")):
            base = f"https://{tenant}.wd5.myworkdayjobs.com"
            rows = [
                liveness.LivenessCandidate(i, f"{base}/{site}/job/{i}", title=f"Intern {i}")
                for i in range(10)
            ]
            _, counts = checker.sweep(client, f"{base}/wday/cxs/{tenant}/{site}/jobs", rows)
            if tenant == "large" and site == "First":
                assert counts["exact_title_requests"] == liveness.WORKDAY_LIST_PAGE_CAP - 1
            if site == "Second":
                assert counts["requests"] == 0
    assert Counter(host for host, _ in requests) == {
        host: liveness.WORKDAY_LIST_PAGE_CAP
        for host in ("large.wd5.myworkdayjobs.com", "small.wd5.myworkdayjobs.com")
    }


@pytest.mark.parametrize("second_status", [429, 503])
def test_workday_circuit_defers_unchecked_rows_and_accounts_for_wall_time(
    monkeypatch, second_status
):
    now = datetime.now(timezone.utc)
    clock = 0.0
    stamped, deferred, closure_calls, requests = [], [], [], []

    def advance(seconds):
        nonlocal clock
        clock += seconds

    candidates = [
        liveness.LivenessCandidate(
            i,
            f"https://{tenant}.wd5.myworkdayjobs.com/Careers/job/{i}",
            title="Engineering Intern",
            source="workday",
            due_at=now - timedelta(hours=i + 1),
        )
        for i, tenant in enumerate(("first", "first", "second", "second", "last", "last"))
    ] + [liveness.LivenessCandidate(6, "https://other.example.org/jobs/6", source="amazon")]

    def respond(request):
        requests.append((request.method, request.url.host))
        advance(2)
        statuses = {
            "first.wd5.myworkdayjobs.com": 429,
            "second.wd5.myworkdayjobs.com": second_status,
        }
        return httpx.Response(statuses.get(request.url.host, 200), text="Engineering Intern")

    mock_http(monkeypatch, respond)
    monkeypatch.setattr(liveness, "sleep", advance)
    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    monkeypatch.setattr(liveness, "select_freshness_candidates", lambda *a, **k: candidates)
    monkeypatch.setattr(liveness, "stamp_checked", lambda _, ids, __: stamped.extend(ids))
    monkeypatch.setattr(liveness, "remember_rate_limit", lambda _, rows, __: deferred.extend(rows))
    monkeypatch.setattr(liveness, "remember_workday_contact", lambda *a: None)
    monkeypatch.setattr(liveness, "store_observations", lambda *a: None)
    monkeypatch.setattr(liveness, "reopen_verified", lambda *a, **k: None)
    monkeypatch.setattr(
        liveness, "mark_closed", lambda *a, **k: closure_calls.extend(k["opportunity_ids"])
    )
    result = liveness.check_listing_liveness(
        None,
        apply=True,
        freshness_mode=True,
        max_seconds=30,
        concurrency=1,
        now=now,
        commit_each_batch=False,
    )
    assert requests == [
        ("POST", "first.wd5.myworkdayjobs.com"),
        ("GET", "other.example.org"),
        ("POST", "second.wd5.myworkdayjobs.com"),
    ]
    assert stamped == [6] and not closure_calls
    assert not deferred and not result.timed_out
    assert (result.scanned, result.alive, result.inconclusive, result.not_attempted_circuit) == (
        1,
        1,
        0,
        6,
    )
    assert result.by_source["workday"].oldest_due_hours == 6
    assert result.workday_tenants["first|wd5|Careers"] == {
        "requested": 1,
        "not_attempted_circuit": 2,
    }
    assert result.workday_tenants["second|wd5|Careers"] == {
        "requested": 1,
        "not_attempted_circuit": 2,
    }
    assert result.workday_tenants["last|wd5|Careers"] == {"not_attempted_circuit": 2}
    assert result.workday_list["429" if second_status == 429 else "5xx"] >= 1
    assert result.workday_cluster_time["wd5"]["http"] == 4


@pytest.mark.parametrize("short_retry", [False, True])
def test_non_workday_circuit_and_short_retry_after(monkeypatch, short_retry):
    clock = 0.0
    starts = []

    def advance(seconds):
        nonlocal clock
        clock += seconds

    def respond(request):
        starts.append(clock)
        headers = {"Retry-After": "4"} if short_retry else {}
        return httpx.Response(429 if len(starts) <= 2 else 200, headers=headers)

    mock_http(monkeypatch, respond)
    monkeypatch.setattr(liveness, "sleep", advance)
    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    candidates = [
        liveness.LivenessCandidate(
            i, f"https://{'www.' if i == 1 else ''}jobicy.com/jobs/{i}", source="jobicy"
        )
        for i in range(3)
    ]
    monkeypatch.setattr(liveness, "select_freshness_candidates", lambda *a, **k: candidates)
    result = liveness.check_listing_liveness(
        None, freshness_mode=True, max_seconds=100, concurrency=1, commit_each_batch=False
    )
    assert starts == ([0, 4, 8] if short_retry else [0, liveness.WORKDAY_BACKOFF_SECONDS])
    assert result.inconclusive == 2
    assert result.not_attempted_circuit == int(not short_retry)
    assert result.alive == int(short_retry)


def test_rate_limited_listing_stays_due_without_storing_a_check(session, monkeypatch):
    now = datetime.now(timezone.utc)
    clock = 0.0

    def advance(delay):
        nonlocal clock
        clock += delay

    rows = [
        listing("arbeitnow", f"https://arbeitnow.example.org/jobs/{i}", now, age=40)
        for i in range(3)
    ]
    session.add_all(rows)
    session.flush()
    original_facts = rows[2].destination_facts
    mock_http(monkeypatch, lambda _: httpx.Response(429))
    monkeypatch.setattr(liveness, "sleep", advance)
    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    result = liveness.check_listing_liveness(
        session, apply=True, freshness_mode=True, now=now, concurrency=1, commit_each_batch=False
    )
    session.expire_all()
    assert result.not_attempted_circuit == 1 and result.inconclusive == 2
    assert [row.closed_at for row in rows] == [None] * 3
    assert rows[2].meta == {liveness_db.RATE_LIMIT_DEFERRED_AT: now.isoformat()}
    assert rows[2].destination_facts == original_facts
    queue = liveness.select_freshness_candidates(session, limit=3, now=now + timedelta(hours=1))
    assert [item.id for item in queue] == [rows[2].id]


def test_total_wall_time_merges_overlapping_buckets_and_sources():
    timing = liveness.LivenessTime()
    timing.intervals["workday", "wd5", "http"].append((1, 4))
    timing.intervals["workday", "wd5", "sleep"].append((4, 6))
    timing.intervals["amazon", None, "http"].append((3, 5))
    assert timing.totals() == {"http": 4, "sleep": 2, "lock": 0, "active": 5}
    assert timing.totals(source="amazon")["active"] == 2


def test_cli_appends_exact_title_and_list_absent_counts(monkeypatch, capsys, tmp_path):
    result = liveness.LivenessResult()
    result.workday_list.update(
        requests=4,
        pages=3,
        verified=2,
        exact_title_requests=2,
        exact_title_verified=1,
        list_absent=1,
    )
    result.by_source["workday"].skipped = 2
    result.by_source["workday"].reasons.update(list_unmatched=1, list_absent=1)
    result.workday_tenants.update(
        {f"tenant{i}|Careers": Counter(not_attempted_circuit=i, verified=1) for i in range(42)}
    )
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setattr(cli, "make_engine", lambda: None)
    monkeypatch.setattr(
        cli, "Session", lambda _: nullcontext(SimpleNamespace(execute=lambda _: None))
    )
    monkeypatch.setattr(cli, "check_listing_liveness", lambda *a, **kw: result)
    monkeypatch.setattr("sys.argv", ["check_listing_liveness", "--dry-run"])
    cli.main()
    lines = capsys.readouterr().out.splitlines()
    assert (
        "LIVENESS SKIPPED workday: total=2 list_unmatched=1 list_absent=1 list_partial=0 not_attempted_circuit=0 not_attempted_budget=0"
        in lines
    )
    summary = next(line for line in lines if line.startswith("LIVENESS WORKDAY LIST:"))
    assert summary.startswith("LIVENESS WORKDAY LIST: requests=4 pages=3 verified=2 timeout=0")
    assert summary.endswith(
        "404=0 410=0 exact_title_requests=2 exact_title_verified=1 list_absent=1"
    )
    assert sum(line.startswith("WORKDAY TENANT ") for line in lines) == 41
    assert any(
        line.startswith(
            "WORKDAY TENANT total: requested=0 verified=42 absent=0 not_attempted_circuit=861"
        )
        for line in lines
    )
    assert not any(line.startswith("WORKDAY TENANT tenant0|") for line in lines)
    report = summary_path.read_text(encoding="utf-8")
    assert "## Listing liveness" in report and "LIVENESS TIME total:" in report
    assert "oldest_due_hours=0.00" in report and summary in report


def test_403_burst_skips_remaining_host_and_far_from_stale_rows(session, monkeypatch):
    now = datetime.now(timezone.utc)
    blocked = [
        listing(
            "himalayas",
            f"https://{'www.' if i % 2 else ''}himalayas.app/jobs/{i}",
            now,
            age=70,
        )
        for i in range(6)
    ]
    far = listing("himalayas", "https://himalayas.app/jobs/far", now, age=10)
    other = listing("jobicy", "https://jobicy.com/jobs/other", now, age=40)
    session.add_all([*blocked, far, other])
    session.flush()
    requests = []

    def respond(request):
        requests.append(request.url.path)
        assert request.url.path != "/jobs/far"
        return httpx.Response(200 if request.url.host == "jobicy.com" else 403)

    mock_http(monkeypatch, respond)
    result = liveness.check_listing_liveness(
        session, apply=True, freshness_mode=True, concurrency=1, now=now, commit_each_batch=False
    )
    assert len(requests) == 4 and "/jobs/other" in requests
    counts = result.by_source["himalayas"]
    assert (counts.inconclusive, counts.closed, counts.not_attempted_circuit) == (3, 0, 3)
    assert counts.reasons == {"403": 3}
    session.expire_all()
    assert sum("liveness_checked_at" in row.meta for row in blocked) == 3
    assert far.meta == {}
    assert all(row.closed_at is None for row in blocked)


def test_workday_403_circuit_is_per_tenant(monkeypatch):
    clock = 0.0
    calls = []

    def advance(delay):
        nonlocal clock
        clock += delay

    def respond(request):
        calls.append(request.url.host)
        return httpx.Response(403)

    monkeypatch.setattr(liveness, "sleep", advance)
    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    checker = liveness.WorkdayLivenessChecker(deadline=500)
    blocked = "https://blocked.wd5.myworkdayjobs.com/wday/cxs/blocked/Site/job/x"
    other = "https://other.wd5.myworkdayjobs.com/wday/cxs/other/Site/job/x"
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        for _ in range(3):
            assert checker._request(client, "GET", blocked).status_code == 403
        with pytest.raises(liveness.RateLimitDeferred):
            checker._request(client, "GET", blocked)
        assert checker._request(client, "GET", other).status_code == 403
    assert len(calls) == 4


@pytest.mark.parametrize("failure", [403, 429, 503, "timeout"])
def test_partial_workday_page_verifies_matches_without_closing_unseen_rows(monkeypatch, failure):
    candidates = [
        liveness.LivenessCandidate(
            i,
            f"https://all.wd5.myworkdayjobs.com/Careers/job/R{i}",
            title=f"Engineering Intern {i}",
            source="workday",
        )
        for i in range(500)
    ]
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            postings = [
                {"externalPath": f"/job/{path}", "title": "Engineering Intern"}
                for path in ("R0", *(f"other-{i}" for i in range(19)))
            ]
            return httpx.Response(200, json={"total": 21, "jobPostings": postings})
        if failure == "timeout":
            raise httpx.ReadTimeout("mock timeout", request=request)
        return httpx.Response(failure)

    mock_http(monkeypatch, respond)
    monkeypatch.setattr(liveness, "select_freshness_candidates", lambda *a, **k: candidates)
    calls_to_write = []
    monkeypatch.setattr(liveness, "remember_workday_contact", lambda *a: None)

    def apply(_session, checks, _observations, gone_ids, *_args, **_kwargs):
        assert not gone_ids
        calls_to_write.extend((candidate.id, status) for candidate, status in checks)
        return set(), set(), {}

    monkeypatch.setattr(liveness, "_apply_checks", apply)
    result = liveness.check_listing_liveness(
        None, apply=True, freshness_mode=True, commit_each_batch=False
    )
    assert len(calls) == result.requested == 2
    assert calls_to_write == [(0, "alive")]
    assert result.alive == 1 and result.closed == result.gone == 0
    cause = {403: "403", 429: "429", 503: "5xx", "timeout": "timeout"}[failure]
    assert result.workday_list[cause] == 1
    assert result.workday_tenants["all|wd5|Careers"] == {
        "requested": 2,
        "verified": 1,
        "list_partial": 499,
    }


def test_reopens_need_more_than_a_retained_rolling_feed_page(session, monkeypatch):
    now = datetime.now(timezone.utc)
    rows = [
        listing("arbeitnow", "https://www.arbeitnow.ch/jobs/archive", now, age=40, closed=True),
        listing("remoteok", "https://remoteok.com/remote-jobs/old", now, age=40, closed=True),
        listing("jobicy", "https://employer.example.org/jobs/expired", now, age=40, closed=True),
        listing("jobicy", "https://employer.example.org/jobs/current", now, age=40, closed=True),
    ]
    session.add_all(rows)
    session.flush()

    def respond(request):
        html = "<h1>Software Engineer Intern</h1>"
        if request.url.path.endswith("/expired"):
            html += "<p>This job posting is no longer available.</p>"
        return httpx.Response(200, text=html)

    mock_http(monkeypatch, respond)
    result = liveness.check_listing_liveness(
        session, apply=True, freshness_mode=True, concurrency=1, now=now, commit_each_batch=False
    )
    session.expire_all()
    assert result.reopened == 1
    assert [row.closed_at is None for row in rows] == [False, False, False, True]
    assert rows[2].destination_facts["status"] == "unknown"
    counts = liveness_reopens.reopen_counts(session, since=now - timedelta(days=7))
    assert [(row.source, row.liveness) for row in counts if row.liveness] == [("jobicy", 1)]


def test_reopen_cli_runs_read_only(engine, monkeypatch, capsys):
    def counts(connection, *, since):
        assert connection.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        assert since < datetime.now(timezone.utc)
        return []

    monkeypatch.setattr(liveness_reopens, "make_engine", lambda: engine)
    monkeypatch.setattr(liveness_reopens, "reopen_counts", counts)
    monkeypatch.setattr("sys.argv", ["liveness_reopens", "--days", "3"])
    liveness_reopens.main()
    assert (
        capsys.readouterr().out.strip()
        == "LIVENESS REOPENS total: days=3 liveness=0 unattributed=0"
    )


def test_ingest_preserves_liveness_reopen_evidence():
    key = "liveness_reopened_at"
    row = SimpleNamespace(category="hackathon", meta={key: "source supplied"})
    assert key not in (_listing_meta(row, None) or {})
    assert _listing_meta(row, None, {key: "stored"})[key] == "stored"
