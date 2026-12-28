"""Workday scheduling, positive CXS evidence, and counts-only output."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from core import models
from pipeline import liveness
from scripts import check_listing_liveness as cli


def workday_url(host: str, path: str, cluster: str = "wd5") -> str:
    return f"https://{host}.{cluster}.myworkdayjobs.com/PrivateSite/job/{path}"


def test_ready_tenants_finish_while_a_500_row_tenant_is_blocked():
    candidates = [
        liveness.LivenessCandidate(i, workday_url("large", str(i))) for i in range(500)
    ] + [
        liveness.LivenessCandidate(500 + i, workday_url(host, str(i), cluster))
        for i, (host, cluster) in enumerate((("small", "wd1"), ("medium", "wd3")) * 12)
    ]
    candidates.append(liveness.LivenessCandidate(524, workday_url("same-cluster", "same")))
    first_large_started = Event()
    release_large = Event()
    other_tenants_finished = Event()
    same_cluster_started = Event()
    active_hosts: set[str] = set()
    completed: list[int] = []
    collisions: list[str] = []
    lock = Lock()

    def check(candidate):
        host = liveness._workday_host(candidate.apply_url)
        with lock:
            if host in active_hosts:
                collisions.append(host)
                return [(candidate, "inconclusive", None)]
            active_hosts.add(host)
        if candidate.id == 0:
            first_large_started.set()
            release_large.wait(5)
        if candidate.id == 524:
            same_cluster_started.set()
        with lock:
            active_hosts.remove(host)
            completed.append(candidate.id)
            if len(completed) == 24 and min(completed) == 500:
                other_tenants_finished.set()
        return [(candidate, "alive", None)]

    with ThreadPoolExecutor(max_workers=1) as runner:
        scheduled = runner.submit(
            lambda: list(
                liveness._checked_batches(
                    candidates,
                    checker=check,
                    concurrency=3,
                    batch_size=50,
                    deadline=monotonic() + 10,
                    cooldown_until={},
                )
            )
        )
        try:
            assert first_large_started.wait(3)
            assert other_tenants_finished.wait(3)
            assert not same_cluster_started.is_set()
        finally:
            release_large.set()
        batches = scheduled.result(timeout=5)

    assert not collisions
    assert [index for index in completed if index < 500] == list(range(500))
    assert sum(len(batch) for batch in batches) == 525
    assert same_cluster_started.is_set()


def test_soft_budget_finishes_in_flight_work_and_leaves_other_rows_unattempted(monkeypatch):
    clock = 0
    candidates = [liveness.LivenessCandidate(i, f"https://example.org/jobs/{i}") for i in range(4)]

    def check(candidate):
        nonlocal clock
        clock = 1
        return [(candidate, "alive", None)]

    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    batches = list(
        liveness._checked_batches(
            candidates,
            checker=check,
            concurrency=1,
            batch_size=50,
            deadline=1,
            cooldown_until={},
        )
    )
    assert batches == [[(candidates[0], "alive", None)]]


@pytest.fixture
def mock_public_dns(monkeypatch):
    original = liveness.inspect_destination
    monkeypatch.setattr(
        liveness,
        "inspect_destination",
        lambda *args, **kwargs: original(*args, resolve=lambda *_: True, **kwargs),
    )


def test_workday_paces_shared_host_across_sites(monkeypatch, mock_public_dns):
    clock = 0.0
    requests = []

    def advance(delay):
        nonlocal clock
        clock += delay

    def respond(_request):
        requests.append(clock)
        return httpx.Response(404)

    monkeypatch.setattr(liveness, "sleep", advance)
    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    checker = liveness.WorkdayLivenessChecker()
    urls = [
        workday_url("paced", "one"),
        workday_url("paced", "two").replace("PrivateSite", "Other"),
        workday_url("different", "three", "wd3"),
    ]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert [checker.check(url, client) for url in urls] == ["closed"] * 3
    assert requests[0] == 0
    assert 1.05 <= requests[1] <= 1.25
    assert requests[2] - requests[1] == pytest.approx(1.0)


@pytest.mark.parametrize(
    "body",
    [
        "<html><h1>Careers</h1></html>",
        "[]",
        '{"error":"unavailable"}',
        '{"jobPostingInfo":{"title":"", "jobDescription":""}}',
        '{"jobPostingInfo":{"title":"Engineer", "jobDescription":[]}}',
    ],
)
def test_workday_requires_posting_detail_on_2xx(body, monkeypatch, mock_public_dns):
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    ) as client:
        observation = liveness.fetch_destination_observation(workday_url("shape", "job"), client)
    assert liveness.observation_liveness(observation) == "inconclusive"
    assert liveness._inconclusive_reason(observation) == "parse_or_shape"


def test_workday_retry_after_past_deadline_defers_employer_then_data_centre(
    monkeypatch, mock_public_dns
):
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    checker = liveness.WorkdayLivenessChecker(monotonic() + 10)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        first = checker.observe(workday_url("rate-limited", "one"), client)
        same_employer = checker.observe(workday_url("rate-limited", "two"), client)
        assert len(calls) == 1
        second = checker.observe(workday_url("another-tenant", "two"), client)
        third = checker.observe(workday_url("third-tenant", "three"), client)
    assert len(calls) == 2
    assert [liveness._inconclusive_reason(row) for row in (first, second)] == ["429", "429"]
    assert same_employer["failure_reason"] == third["failure_reason"] == "deferred_rate_limited"


@pytest.mark.parametrize("signal", [429, 503, "timeout"])
def test_shared_cluster_backoff_keeps_other_work_running(signal, monkeypatch, mock_public_dns):
    clock = 0.0
    now = datetime(2026, 11, 26, tzinfo=timezone.utc)
    calls = []
    # Two refusals in a row, or three lost connections, pause the data centre.
    refused = 3 if signal == "timeout" else 2
    urls = [workday_url(f"refused{i}", "throttle") for i in range(refused)] + [
        workday_url("next", "ok"),
        workday_url("different", "ok", "wd12"),
        "https://other-source.example.org/jobs/ok",
    ]
    candidates = [liveness.LivenessCandidate(i, url) for i, url in enumerate(urls)]
    from crawlers import workday

    parse_retry_after = workday.retry_after_seconds
    monkeypatch.setattr(
        workday,
        "retry_after_seconds",
        lambda response: parse_retry_after(response, now=lambda: now),
    )

    def advance(delay):
        nonlocal clock
        clock += delay

    def respond(request):
        calls.append((request.url.host, clock))
        if request.url.path.endswith("/throttle"):
            if signal == "timeout":
                raise httpx.ReadTimeout("fixture timeout", request=request)
            headers = {
                "Retry-After": (
                    "47"
                    if signal == 429
                    else format_datetime(now + timedelta(seconds=47), usegmt=True)
                )
            }
            return httpx.Response(signal, headers=headers)
        return httpx.Response(
            200, json={"jobPostingInfo": {"title": "Test Engineer", "jobDescription": ""}}
        )

    monkeypatch.setattr(liveness, "monotonic", lambda: clock)
    monkeypatch.setattr(liveness, "sleep", advance)
    checker = liveness.WorkdayLivenessChecker(deadline=120)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:

        def check(candidate):
            observation = liveness.fetch_destination_observation(
                candidate.apply_url, client, workday_checker=checker
            )
            return [(candidate, liveness.observation_liveness(observation), observation)]

        batches = liveness._checked_batches(
            candidates,
            checker=check,
            concurrency=1,
            batch_size=50,
            deadline=120,
            cooldown_until=checker.cooldown_until,
        )
        outcomes = {
            candidate.id: (status, liveness._inconclusive_reason(observation))
            for batch in batches
            for candidate, status, observation in batch
        }

    reason = {429: "429", 503: "5xx", "timeout": "timeout"}[signal]
    assert [outcomes[i] for i in range(refused)] == [("inconclusive", reason)] * refused
    assert all(outcomes[i][0] == "alive" for i in range(refused, len(urls)))
    cluster_calls = [(host, at) for host, at in calls if ".wd5." in host]
    last_refusal, resumed = cluster_calls[refused - 1][1], cluster_calls[refused][1]
    assert len(cluster_calls) == refused + 1
    # A third failure in a row doubles the first 30 second pause.
    assert resumed == pytest.approx(last_refusal + (60 if signal == "timeout" else 30))
    assert last_refusal < 10
    assert all(at < resumed for host, at in calls if ".wd5." not in host)
    if signal != "timeout":
        assert checker.pacing.tenant_until[cluster_calls[0][0]] == cluster_calls[0][1] + 47


def test_every_scanned_verdict_is_counted_per_source(monkeypatch):
    candidates = [
        liveness.LivenessCandidate(index, f"https://example.com/{index}", source="jobicy")
        for index in range(4)
    ]
    verdicts = dict(
        zip((row.apply_url for row in candidates), ("alive", "closed", "closed", "inconclusive"))
    )
    monkeypatch.setattr(liveness, "select_candidates", lambda *a, **k: candidates)
    monkeypatch.setattr(liveness, "stamp_checked", lambda *a: None)
    monkeypatch.setattr(liveness, "store_observations", lambda *a: None)
    monkeypatch.setattr(liveness, "reopen_verified", lambda *a, **k: None)
    monkeypatch.setattr(liveness, "mark_closed", lambda *a, **k: k["confirmed_ids"].add(1))
    monkeypatch.setattr(liveness, "closure_rejection_reasons", lambda *a: {2: "url_changed"})
    result = liveness.check_listing_liveness(
        None, apply=True, checker=verdicts.__getitem__, commit_each_batch=False
    )
    for counts in (result, result.by_source["jobicy"]):
        assert counts.alive == counts.closed == counts.not_applied == counts.inconclusive == 1
        assert (
            counts.scanned
            == counts.alive + counts.closed + counts.not_applied + counts.inconclusive
        )
        assert counts.reasons == {"other": 1}
        assert counts.not_applied_reasons == {"url_changed": 1}


@pytest.mark.parametrize("apply", [True, False])
def test_source_totals_and_all_reason_buckets_in_cli(
    engine,
    monkeypatch,
    capsys,
    mock_public_dns,
    apply,
):
    real_client = httpx.Client
    now = datetime.now(timezone.utc)
    suffix = uuid4().hex
    scenarios = {
        "timeout": "workday",
        "403": "workday",
        "429": "workday",
        "503": "workday",
        "401": "workday",
        "shape": "workday",
        "budget": "workday",
        "302": "workday",
        "parked": "workday",
        "404": "workday",
        "410": "amazon",
        "fresh-reopen": "amazon",
        "200": "custom-private-source",
    }

    def respond(request):
        scenario = request.url.path.rsplit("/", 1)[-1]
        if scenario == "timeout":
            raise httpx.ReadTimeout("private-transport-message", request=request)
        if scenario == "budget":
            raise liveness.CheckBudgetExceeded
        if scenario in {"shape", "fresh-reopen"}:
            return httpx.Response(200, text="<h1>Senior Engineer</h1>")
        if scenario == "parked":
            return httpx.Response(200, text="This domain is for sale")
        return httpx.Response(int(scenario), headers={"Retry-After": "0"})

    monkeypatch.setattr(
        liveness,
        "public_client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "make_engine", lambda: engine)
    notified = []
    monkeypatch.setattr(cli, "notify_changed", notified.append)
    monkeypatch.setattr("sys.argv", ["check_listing_liveness", "--apply" if apply else "--dry-run"])

    with Session(engine) as setup:
        rows = [
            models.Opportunity(
                slug=f"private-{suffix}-{scenario}",
                title="Senior Engineer",
                category="job",
                status="active",
                apply_url=(
                    workday_url("private-tenant", scenario, f"wd{index}")
                    if source == "workday"
                    else f"https://private-host.example.org/jobs/{scenario}"
                ),
                primary_source=source,
                first_seen_at=now - timedelta(days=50),
                last_seen_at=(
                    now + timedelta(days=1) if scenario == "410" else now - timedelta(days=9)
                ),
                closed_at=now - timedelta(days=2) if scenario == "fresh-reopen" else None,
                meta={"closed_reason": "rolling_window_ttl"} if scenario == "fresh-reopen" else {},
            )
            for index, (scenario, source) in enumerate(scenarios.items(), start=1)
        ]
        setup.add_all(rows)
        setup.flush()
        candidates = [
            liveness.LivenessCandidate(
                row.id, row.apply_url, title=row.title, source=row.primary_source
            )
            for row in rows
        ]
        monkeypatch.setattr(liveness, "select_freshness_candidates", lambda *a, **k: candidates)
        # Bind the CLI to the fixture transaction so it can see the uncommitted rows.
        connection = setup.connection()
        monkeypatch.setattr(cli, "Session", lambda _: Session(connection))
        before = [(row.meta, row.destination_facts, row.closed_at) for row in rows]
        cli.main()
        lines = capsys.readouterr().out.splitlines()
        if not apply:
            setup.expire_all()
            assert [(row.meta, row.destination_facts, row.closed_at) for row in rows] == before
            assert not notified

    assert lines[:10] == [
        f"mode: {'apply' if apply else 'dry-run'}",
        "listings scanned: 12",
        f"listings closed: {1 if apply else 2}",
        "listings alive: 2",
        f"listings reopened: {int(apply)}",
        "listings inconclusive: 8",
        f"closed verdicts not applied: {int(apply)}",
        "time budget exhausted: no",
        "not_attempted_circuit: 0",
        "not_attempted_budget: 1",
    ]
    assert (
        f"LIVENESS SOURCE amazon: requested=2 scanned=2 verified=1 closed={int(not apply)} "
        f"reopened={int(apply)} inconclusive=0 absent=1 not_applied={int(apply)} "
        "not_attempted_circuit=0 not_attempted_budget=0 oldest_due_hours=0.00"
    ) in lines
    assert ("LIVENESS CLOSED NOT APPLIED amazon: seen_after_scan=1" in lines) is apply
    assert (
        "LIVENESS SOURCE workday: requested=10 scanned=9 verified=0 closed=1 reopened=0 inconclusive=8 "
        "absent=1 not_applied=0 not_attempted_circuit=0 not_attempted_budget=1 oldest_due_hours=0.00"
    ) in lines
    assert (
        "LIVENESS SOURCE other: requested=1 scanned=1 verified=1 closed=0 reopened=0 inconclusive=0 "
        "absent=0 not_applied=0 not_attempted_circuit=0 not_attempted_budget=0 oldest_due_hours=0.00"
    ) in lines
    assert (
        "LIVENESS INCONCLUSIVE workday: timeout=1 403=1 429=1 5xx=1 other_4xx=1 "
        "parse_or_shape=1 redirect=1 lock_or_budget=0 other=1"
    ) in lines
    assert "private" not in "\n".join(
        line for line in lines if not line.startswith("WORKDAY TENANT ")
    )
    assert any(line.startswith("WORKDAY TENANT private-tenant|wd1|PrivateSite:") for line in lines)
