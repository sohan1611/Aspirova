"""TRUST-02 contracts; database cases use only the caller's disposable DB."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from core import models
from core.destination_facts import classify_destination_facts, retain_alive_verification, url_key
from core.freshness import (
    SOURCE_CADENCE,
    cadence,
    is_stale,
    last_verified,
    public_freshness,
    stale_expression,
    verified_expression,
)
from crawlers import runner
from pipeline.crawl_safety import batch_blocks_source, permits_absence
from pipeline.destination_check import inspect_destination
from pipeline.expire import expire_missing_opportunities
from pipeline.liveness import check_listing_liveness
from pipeline.retirement import retire_rolling_window_listings

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


def listing(source="greenhouse", *, age=200, **kwargs):
    return models.Opportunity(
        slug=uuid.uuid4().hex,
        title="Software Engineer Intern",
        apply_url=f"https://example.org/postings/{uuid.uuid4().hex}",
        primary_source=source,
        last_seen_at=NOW - timedelta(hours=age),
        status="active",
        **kwargs,
    )


def observation(row, status="alive", code=200, now=NOW, **kwargs):
    return {
        "url_key": url_key(row.apply_url),
        "status": status,
        "http_status": code,
        "checked_at": now.isoformat(),
        "warnings": [],
        **kwargs,
    }


def facts(row, status="alive", code=200, now=NOW):
    return classify_destination_facts(
        row.apply_url, observation=observation(row, status, code, now)
    )


def test_every_adapter_has_one_cadence_and_defaults_are_safe():
    assert set(runner.ATS_ADAPTERS) | set(runner.AGGREGATOR_ADAPTERS) == set(SOURCE_CADENCE)
    assert cadence(None) == cadence("future-source")
    assert all(
        c.crawl_hours <= c.target_hours < c.stale_hours and c.check_hours < c.stale_hours
        for c in SOURCE_CADENCE.values()
    )


@pytest.mark.parametrize("source", sorted(SOURCE_CADENCE))
def test_stale_boundary_and_reseen_soft_reopen(source):
    row = listing(source, age=cadence(source).stale_hours)
    assert not is_stale(row, NOW)
    assert is_stale(row, NOW + timedelta(seconds=1))
    assert row.closed_at is None
    row.last_seen_at = NOW
    assert not is_stale(row, NOW)


def test_positive_check_retained_through_unknown_and_cleared_on_destination_change():
    row = listing(age=1000)
    row.destination_facts = retain_alive_verification(facts(row))
    assert last_verified(row) == NOW
    assert not is_stale(row, NOW)
    for status, code in (
        ("unknown", 403),
        ("unknown", 429),
        ("unknown", 503),
        ("unknown", None),
        ("sign_in_required", 401),
        ("gone", 404),
    ):
        row.destination_facts = retain_alive_verification(
            facts(row, status, code, NOW + timedelta(hours=1)), row.destination_facts
        )
        assert last_verified(row) == NOW
    row.apply_url += "/changed"
    row.destination_facts = retain_alive_verification(
        facts(row, "unknown", 403), row.destination_facts
    )
    assert is_stale(row, NOW)


def test_recent_unknown_is_not_verification_and_sql_uses_the_same_evidence():
    row = listing(age=1000)
    row.destination_facts = facts(row, "unknown", 403)
    assert last_verified(row) == row.last_seen_at
    assert is_stale(row, NOW)
    sql = str(stale_expression(NOW).compile(dialect=postgresql.dialect()))
    assert "last_seen_at" in sql and "destination_facts" in sql and "make_interval" in sql


def test_old_posting_stays_stale_after_positive_verification():
    from core.opportunity_filters import is_stale_opportunity

    row = listing(
        age=1000, posted_at=NOW - timedelta(days=400), first_seen_at=NOW - timedelta(days=400)
    )
    assert is_stale_opportunity(row, NOW)
    row.destination_facts = retain_alive_verification(facts(row))
    assert is_stale_opportunity(row, NOW)
    assert is_stale(row, NOW)
    row.destination_facts = facts(row, "unknown", 403)
    row.last_seen_at = NOW
    assert is_stale_opportunity(row, NOW)
    assert is_stale(row, NOW)


@pytest.mark.parametrize(
    "status,coverage,found,errors",
    [
        ("failed", "complete", 1000, 1),
        ("partial", "complete", 1000, 0),
        ("running", "complete", 1000, 0),
        ("success", "partial", 1000, 0),
        ("success", "complete", 0, 0),
        ("success", "complete", 100, 0),
        ("success", "complete", 1000, 1),
    ],
)
def test_circuit_breaker_failed_incomplete_empty_or_short_run(status, coverage, found, errors):
    history = [_complete_run(NOW - timedelta(days=age), 1000) for age in range(1, 8)]
    run = {
        "status": status,
        "finished_at": NOW,
        "listings_found": found,
        "errors": errors,
        "log": {"coverage": {"status": coverage}},
    }
    assert not permits_absence(run, history)
    run.update(
        status="success", listings_found=1000, errors=0, log={"coverage": {"status": "complete"}}
    )
    assert permits_absence(run, history)


def _complete_run(at, found):
    return {"status": "success", "finished_at": at, "listings_found": found}


def test_absence_holds_without_an_earlier_baseline():
    assert not permits_absence(_complete_run(NOW, 100), [])


@pytest.mark.parametrize("interruption", [None, "same_day", "gap", "failed"])
def test_only_seven_consecutive_short_days_reset_the_absence_baseline(interruption):
    latest = _complete_run(NOW, 40)
    history = [_complete_run(NOW - timedelta(days=age), 40) for age in range(1, 7)]
    if interruption == "same_day":
        history[5]["finished_at"] = history[4]["finished_at"] - timedelta(hours=1)
    elif interruption == "gap":
        history[5]["finished_at"] -= timedelta(days=1)
    elif interruption == "failed":
        history[5]["status"] = "failed"
    history += [_complete_run(NOW - timedelta(days=age), 100) for age in range(8, 15)]
    assert permits_absence(latest, history) == (interruption is None)


def test_a_short_run_cannot_lower_the_next_runs_threshold():
    history = [_complete_run(NOW - timedelta(days=1), 40)]
    history += [_complete_run(NOW - timedelta(days=2), 100)]
    assert not permits_absence(_complete_run(NOW, 45), history)


def test_a_new_volume_baseline_still_holds_an_anomalous_latest_run():
    history = [_complete_run(NOW - timedelta(days=age), 40) for age in range(1, 7)]
    history.append(_complete_run(NOW - timedelta(days=7), 100))
    assert not permits_absence(_complete_run(NOW, 1), history)


@pytest.mark.parametrize(
    "status,finished,boards,complete,blocks",
    [
        ("running", None, None, None, True),
        ("running", NOW, 404, 404, True),
        ("failed", NOW, 404, 404, True),
        ("partial", None, 404, 400, True),
        # A partial run from before the counts existed says nothing about scale.
        ("partial", NOW, None, None, True),
        ("partial", NOW, 404, 201, True),
        ("partial", NOW, 404, 202, False),
        ("partial", NOW, 404, 390, False),
        ("success", NOW, 404, 404, False),
        ("success", NOW, None, None, False),
    ],
)
def test_a_source_is_held_only_when_its_batch_failed_broadly(
    status, finished, boards, complete, blocks
):
    log = {"freshness_batch": True}
    if boards is not None:
        log |= {"boards": boards, "boards_complete": complete}
    assert batch_blocks_source({"status": status, "finished_at": finished, "log": log}) == blocks


@pytest.mark.parametrize("code", [403, 429, 500, 503])
def test_unknown_never_becomes_gone_or_positive_verification(code):
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(code))
    ) as client:
        result = inspect_destination("https://example.org/jobs/1", client, resolve=lambda *_: True)
    assert result["status"] == "unknown"


@pytest.mark.parametrize(
    "location,body,same",
    [
        (None, "Software Engineer Intern", True),
        (None, "Welcome to our careers page", False),
        ("/careers", "Software Engineer Intern", False),
    ],
)
def test_rescue_requires_same_posting_title_and_path(location, body, same):
    def respond(request):
        if location and request.url.path == "/jobs/1":
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = inspect_destination(
            "https://example.org/jobs/1",
            client,
            expected_title="Software Engineer Intern",
            resolve=lambda *_: True,
        )
    assert result.get("same_posting", False) == same


@pytest.mark.parametrize(
    "host,robots,same",
    [
        ("jobs.lever.co", '<meta name="robots" content="noindex">', False),
        ("jobs.eu.lever.co", '<meta name="robots" content="noindex">', False),
        ("jobs.lever.co", "", True),
        ("jobs.ashbyhq.com", '<meta name="robots" content="noindex,nofollow" />', False),
        ("jobs.ashbyhq.com", "", True),
        # Other sites use noindex for their own reasons, so it proves nothing there.
        ("example.org", '<meta name="robots" content="noindex">', True),
    ],
)
def test_rescue_ignores_the_page_of_a_job_the_board_no_longer_lists(host, robots, same):
    body = f"<head>{robots}</head><h1>Software Engineer Intern</h1><a>Apply for this job</a>"
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))
    ) as client:
        result = inspect_destination(
            f"https://{host}/example/jobs/1",
            client,
            expected_title="Software Engineer Intern",
            resolve=lambda *_: True,
        )
    assert result["status"] == "alive"
    assert result["same_posting"] == same


@pytest.fixture
def db_session(engine):
    with engine.connect() as connection:
        tx = connection.begin()
        with Session(bind=connection) as session:
            yield session
        tx.rollback()


@pytest.mark.parametrize("source", ["remoteok", "himalayas", "greenhouse", "unstop"])
def test_soft_aging_never_writes_hard_closure_and_positive_check_clears_it(
    db_session, source, monkeypatch
):
    from pipeline import liveness

    now = datetime.now(timezone.utc)
    row = listing(source, age=5000)
    db_session.add(row)
    db_session.flush()
    retire_rolling_window_listings(db_session)
    assert row.closed_at is None
    assert is_stale(row, now)
    monkeypatch.setattr(
        liveness,
        "fetch_destination_observation",
        lambda url, *_a, **_kw: {
            "url_key": url_key(url),
            "status": "alive",
            "http_status": 200,
            "checked_at": now.isoformat(),
            "warnings": [],
            "same_posting": True,
        },
    )
    result = check_listing_liveness(
        db_session,
        apply=True,
        freshness_mode=True,
        now=now,
        commit_each_batch=False,
    )
    db_session.expire_all()
    assert result.alive >= 1
    assert not is_stale(row, now)


def test_crawl_presence_reopens_legacy_ttl_and_inventory_absence(db_session):
    now = datetime.now(timezone.utc)
    rows = [
        listing(
            "himalayas",
            closed_at=now - timedelta(days=1),
            meta={"closed_reason": "rolling_window_ttl"},
        ),
        listing("greenhouse", closed_at=now - timedelta(days=1), meta={"closed_reason": "absence"}),
    ]
    db_session.add_all(rows)
    db_session.flush()
    runner._reopen_seen_rolling_listings(db_session, [rows[0].id])
    runner._reopen_seen_inventory_listings(db_session, [rows[1].id])
    db_session.expire_all()
    assert all(row.closed_at is None for row in rows)


@pytest.mark.parametrize(
    "reason,days,keeps_version",
    [("absence", 13, True), ("absence", 15, False), ("dead_board", 1, False)],
)
def test_only_recent_absence_reopens_keep_the_alert_version(
    db_session, reason, days, keeps_version
):
    from core.alert_identity import version_key

    now = datetime.now(timezone.utc)
    old_version = (now - timedelta(days=30)).isoformat()
    row = listing(
        closed_at=now - timedelta(days=days),
        meta={
            "closed_reason": reason,
            "alert_reopened_after": old_version,
            "alert_reopened_at": old_version,
        },
    )
    db_session.add(row)
    db_session.flush()
    version = version_key(row, "digest")
    runner._reopen_seen_inventory_listings(db_session, [row.id])
    db_session.expire_all()
    assert row.closed_at is None and "closed_reason" not in row.meta
    assert (version_key(row, "digest") == version) == keeps_version
    assert (row.meta["alert_reopened_at"] == old_version) == keeps_version


def test_rescue_reopens_same_posting_but_not_gone_or_generic_page(db_session, monkeypatch):
    from pipeline import liveness

    now = datetime.now(timezone.utc)
    rows = [listing("remoteok", closed_at=now - timedelta(days=1)) for _ in range(3)]
    db_session.add_all(rows)
    db_session.flush()
    obs = {
        rows[0].apply_url: observation(rows[0], now=now, same_posting=True),
        rows[1].apply_url: observation(rows[1], "gone", 404, now),
        rows[2].apply_url: observation(rows[2], now=now, same_posting=False),
    }
    monkeypatch.setattr(liveness, "fetch_destination_observation", lambda url, *a, **k: obs[url])
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    result = check_listing_liveness(
        db_session, apply=True, rescue=True, now=now, concurrency=1, commit_each_batch=False
    )
    db_session.expire_all()
    assert result.reopened == 1
    assert rows[0].closed_at is None
    assert all(row.closed_at is not None for row in rows[1:])


@pytest.mark.parametrize(
    "status,found", [("failed", 1000), ("partial", 1000), ("running", 0), ("success", 100)]
)
def test_failed_or_short_full_inventory_crawl_never_closes_catalogue(db_session, status, found):
    now = datetime.now(timezone.utc)
    source = models.Source(slug=uuid.uuid4().hex, adapter_key="unstop", type="aggregator")
    company = models.Company(slug=uuid.uuid4().hex, name="Fixture company")
    db_session.add_all([source, company])
    db_session.flush()
    rows = [listing("unstop", company_id=company.id) for _ in range(10)]
    db_session.add_all(rows)
    db_session.add(
        models.SourceState(source_id=source.id, page_key="aggregator", last_crawled_at=now)
    )
    for age in range(1, 8):
        db_session.add(
            models.CrawlRun(
                source_id=source.id,
                started_at=now - timedelta(days=age),
                finished_at=now - timedelta(days=age),
                status="success",
                listings_found=1000,
                log={"coverage": {"status": "complete"}},
            )
        )
    db_session.add(
        models.CrawlRun(
            source_id=source.id,
            started_at=now,
            finished_at=now if status != "running" else None,
            status=status,
            listings_found=found,
            log={"coverage": {"status": "complete"}},
        )
    )
    db_session.flush()
    expire_missing_opportunities(db_session)
    db_session.expire_all()
    assert all(row.closed_at is None for row in rows)


@pytest.mark.parametrize(
    "source_key",
    ["remoteok", "himalayas", "arbeitnow", "jobicy", "hackerearth", "amazon", "workday", "drdo"],
)
def test_partial_sources_never_close_on_absence_even_with_apparently_complete_run(
    db_session, source_key
):
    now = datetime.now(timezone.utc)
    source = models.Source(
        slug=uuid.uuid4().hex,
        adapter_key=source_key,
        type="ats" if source_key in {"amazon", "workday"} else "aggregator",
    )
    company = models.Company(
        slug=uuid.uuid4().hex, name="Fixture", ats_type=source_key, ats_board_id=uuid.uuid4().hex
    )
    db_session.add_all([source, company])
    db_session.flush()
    row = listing(source_key, company_id=company.id)
    db_session.add_all(
        [
            row,
            models.SourceState(
                source_id=source.id, page_key=company.ats_board_id, last_crawled_at=now
            ),
            models.CrawlRun(
                source_id=source.id,
                status="success",
                started_at=now,
                finished_at=now,
                listings_found=1000,
                log={"coverage": {"status": "complete"}},
            ),
        ]
    )
    db_session.flush()
    expire_missing_opportunities(db_session)
    db_session.expire_all()
    assert row.closed_at is None


def test_ats_journal_marks_running_before_fetch_and_finishes_only_covered_sources(monkeypatch):
    from types import SimpleNamespace

    events = []

    class Journal:
        def __init__(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def add(self, row):
            row.id = row.source_id
            events.append(("add", row.status, row.log))

        def flush(self):
            pass

        def commit(self):
            events.append(("commit",))

        def execute(self, statement, rows=None):
            if rows is None:
                events.append(("finish", statement.compile().params))
            else:
                omitted.extend(rows)

    omitted = []
    monkeypatch.setattr(runner, "Session", Journal)
    jobs = [
        SimpleNamespace(source_id=i, board_token=f"board-{i}", company_slug=f"co-{i}")
        for i in (1, 2, 3, 4)
    ]
    ids = runner._begin_ats_freshness_batch(object(), 1, jobs)
    assert ids == {1: 1, 2: 2, 3: 3, 4: 4}
    assert events[-1] == ("commit",)
    assert all(event[1] == "running" for event in events if event[0] == "add")
    runner._finish_ats_freshness_batch(
        object(),
        ids,
        jobs,
        {
            0: {"status": "complete"},
            1: {"status": "complete"},
            2: {"status": "complete"},
            3: {"status": "partial"},
        },
        recorded_statuses={0: "success", 2: "partial", 3: "success"},
    )
    finishes = [event[1]["status"] for event in events if event[0] == "finish"]
    assert finishes == ["success", "partial", "partial", "partial"]
    # The unrecorded board gets its own partial run, so it holds its listings.
    assert [(row["source_id"], row["status"], row["log"]) for row in omitted] == [
        (
            2,
            "partial",
            {"company_slug": "co-2", "board_token": "board-2", "board_state": "not_recorded"},
        )
    ]


def test_no_transaction_during_cadence_network_batches(monkeypatch):
    from pipeline import liveness

    class TrackingSession:
        in_transaction = True

        def commit(self):
            self.in_transaction = False

    session = TrackingSession()
    candidates = [liveness.LivenessCandidate(i, f"https://example.org/jobs/{i}") for i in (1, 2)]
    monkeypatch.setattr(liveness, "select_freshness_candidates", lambda *_a, **_kw: candidates)
    monkeypatch.setattr(
        liveness, "stamp_checked", lambda *_: setattr(session, "in_transaction", True)
    )
    monkeypatch.setattr(liveness, "store_observations", lambda *_: None)
    monkeypatch.setattr(liveness, "reopen_verified", lambda *_a, **_kw: 0)
    monkeypatch.setattr(liveness, "mark_closed", lambda *_a, **_kw: 0)

    def network(_):
        assert not session.in_transaction
        return "alive"

    result = check_listing_liveness(
        session, apply=True, freshness_mode=True, batch_size=1, checker=network
    )
    assert result.alive == 2
    assert not session.in_transaction


def test_slo_cli_enforces_read_only_before_measurement(monkeypatch, capsys):
    from scripts import freshness_slo

    events = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def begin(self):
            return self

        def execute(self, statement):
            events.append(str(statement))

    class Engine:
        def connect(self):
            return Connection()

        def dispose(self):
            events.append("disposed")

    monkeypatch.setattr(freshness_slo, "make_engine", Engine)

    def measure(_):
        assert "READ ONLY" in events[0] and "REPEATABLE READ" in events[0]
        return []

    monkeypatch.setattr(freshness_slo, "measure", measure)
    freshness_slo.main()
    assert events[-1] == "disposed"
    assert "source=greenhouse visible=0" in capsys.readouterr().out


def test_sql_freshness_matches_python_and_read_only_measurement(db_session):
    from scripts.freshness_slo import measure
    from core.opportunity_filters import exclude_stale_opportunities

    baseline = measure(db_session)
    row = listing(
        age=1000, posted_at=NOW - timedelta(days=400), first_seen_at=NOW - timedelta(days=400)
    )
    row.destination_facts = retain_alive_verification(facts(row))
    db_session.add(row)
    db_session.flush()
    sql_stale = db_session.scalar(
        select(stale_expression(NOW)).where(models.Opportunity.id == row.id)
    )
    assert sql_stale == is_stale(row, NOW)
    assert (
        db_session.scalar(
            select(models.Opportunity.id).where(
                models.Opportunity.id == row.id, exclude_stale_opportunities(NOW)
            )
        )
        is None
    )
    assert measure(db_session) == baseline


def test_recovery_revalidation_selects_only_stale_or_closed_returned_rows(db_session):
    # _note_freshness_recoveries compares against the database clock (func.now()),
    # so these rows are dated from the real clock. Dated from the fixed NOW, the
    # "seen an hour ago" row turned stale once NOW fell a week behind (3 Dec 2026).
    now = datetime.now(timezone.utc)

    def row(age, **kwargs):
        item = listing(**kwargs)
        item.last_seen_at = now - timedelta(hours=age)
        return item

    rows = [
        row(1000),
        row(1),
        row(1, closed_at=now - timedelta(days=1)),
        row(1000, posted_at=now - timedelta(days=400)),
        row(1000),
    ]
    db_session.add_all(rows)
    db_session.flush()
    recovered = set()
    runner._note_freshness_recoveries(db_session, [row.id for row in rows[:4]], recovered)
    assert recovered == {rows[0].slug, rows[2].slug}
    assert not db_session.dirty


def test_deploy_preview_counts_only_new_verification_exclusions(db_session, capsys):
    from scripts.freshness_slo import measure, report

    now = datetime.now(timezone.utc)
    before = {(r["scope"], r["key"]): r for r in measure(db_session)}

    def row(source, hours, *, days=1, deadline=None, alive=False):
        item = listing(source, posted_at=now - timedelta(days=days), deadline=deadline)
        item.last_seen_at = now - timedelta(hours=hours)
        if alive:
            item.destination_facts = retain_alive_verification(facts(item, now=now))
        return item

    db_session.add_all(
        [
            row("greenhouse", 1),
            row("greenhouse", 200),
            row("greenhouse", 200, alive=True),
            row("remoteok", 800),
            row("https://not-a-public-source.example", 300),
            row("lever", 1, days=400, alive=True),
            row("lever", 1, days=400, deadline=now + timedelta(days=1)),
        ]
    )
    db_session.flush()
    rows = measure(db_session)
    after = {(r["scope"], r["key"]): r for r in rows}
    for scope, key, visible, stale in [
        ("source", "greenhouse", 3, 1),
        ("source", "remoteok", 1, 1),
        ("source", "other", 1, 1),
        ("source", "lever", 1, 0),
        ("total", "all", 6, 3),
    ]:
        assert (
            after[scope, key]["visible"] - before.get((scope, key), {}).get("visible", 0) == visible
        )
        assert after[scope, key]["stale"] - before.get((scope, key), {}).get("stale", 0) == stale
    report(rows)
    output = capsys.readouterr().out
    assert "FRESHNESS IMPACT: total=all" in output
    assert "would_be_hidden_or_stale=" in output
    assert "://" not in output


def test_landing_staleness_is_a_row_predicate():
    from sqlalchemy import func
    from core.opportunity_filters import exclude_stale_opportunities

    sql = str(
        select(func.count())
        .select_from(models.Opportunity)
        .where(exclude_stale_opportunities())
        .compile(dialect=postgresql.dialect())
    )
    assert sql.upper().count("SELECT") == 1
    assert "first_seen_at" in sql and "last_seen_at" in sql and "destination_facts" in sql


@pytest.mark.parametrize("source", ["workday", "amazon"])
@pytest.mark.parametrize("code", [200, 401, 403, 429, 503, "timeout"])
def test_destination_worker_refreshes_only_positive_posting_evidence(
    db_session, monkeypatch, source, code
):
    from pipeline import liveness

    now = datetime.now(timezone.utc)
    row = listing(source)
    row.last_seen_at = now - timedelta(days=10)
    if source == "workday":
        sample = Path(__file__).with_name("fixtures") / "workday_detail_sample.json"
        payload = json.loads(sample.read_text(encoding="utf-8-sig"))
        row.apply_url = payload["jobPostingInfo"]["externalUrl"]
        row.title = payload["jobPostingInfo"]["title"]
    else:
        row.apply_url = "https://www.amazon.jobs/en/jobs/123456/software-engineer-intern"
    db_session.add(row)
    db_session.flush()
    freshness = select(verified_expression(), stale_expression(now)).where(
        models.Opportunity.id == row.id
    )
    assert db_session.execute(freshness).one() == (row.last_seen_at, True)
    apply_url, title = row.apply_url, row.title

    def respond(request):
        if source == "workday":
            assert request.url.path.startswith("/wday/cxs/")
        else:
            assert str(request.url) == apply_url
        if code == "timeout":
            raise httpx.ReadTimeout("fixture timeout", request=request)
        if source == "workday" and code == 200:
            return httpx.Response(code, json=payload)
        body = f"<h1>{title}</h1>" if code == 200 else "Unavailable"
        return httpx.Response(code, text=body, headers={"Retry-After": "0"})

    client = httpx.Client
    monkeypatch.setattr(
        liveness,
        "public_client",
        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
    )
    monkeypatch.setattr(liveness, "sleep", lambda _: None)
    monkeypatch.setattr(
        liveness,
        "inspect_destination",
        lambda *args, **kwargs: inspect_destination(*args, resolve=lambda *_: True, **kwargs),
    )
    result = check_listing_liveness(
        db_session, apply=True, freshness_mode=True, now=now, limit=1, commit_each_batch=False
    )
    db_session.refresh(row)
    assert row.closed_at is None
    if code == 200:
        assert result.alive == 1
        assert row.destination_facts["observation"]["same_posting"] is True
        assert row.destination_facts["observation"]["http_status"] == 200
        assert row.destination_facts["last_alive_at"] == row.destination_facts["checked_at"]
        verified = datetime.fromisoformat(row.destination_facts["checked_at"])
        assert db_session.execute(freshness).one() == (verified, False)
        assert last_verified(row) == verified
    else:
        assert result.inconclusive == 1
        assert row.destination_facts["status"] == ("sign_in_required" if code == 401 else "unknown")
        assert "last_alive_at" not in row.destination_facts
        assert db_session.execute(freshness).one() == (row.last_seen_at, True)
        assert last_verified(row) == row.last_seen_at


@pytest.mark.parametrize("source", ["workday", "amazon"])
@pytest.mark.parametrize("code,same", [(None, True), (None, False), (None, "true"), (403, True)])
def test_read_and_retention_support_code_less_api_confirmation(db_session, source, code, same):
    row = listing(source, age=1000)
    row.destination_facts = classify_destination_facts(
        row.apply_url, observation=observation(row, code=code, same_posting=same)
    )
    db_session.add(row)
    db_session.flush()
    confirmed = same is True and code is None
    expected = NOW if confirmed else row.last_seen_at
    freshness = select(verified_expression(), stale_expression(NOW)).where(
        models.Opportunity.id == row.id
    )
    assert db_session.execute(freshness).one() == (expected, not confirmed)
    assert last_verified(row) == expected

    row.destination_facts = retain_alive_verification(
        facts(row, "unknown", 429, NOW + timedelta(hours=1)), row.destination_facts
    )
    db_session.flush()
    assert db_session.execute(freshness).one() == (expected, not confirmed)
    assert last_verified(row) == expected


def test_liveness_prioritizes_explicit_deadlines_rate_deferrals_then_oldest(db_session):
    from pipeline.liveness_db import RATE_LIMIT_DEFERRED_AT, select_freshness_candidates

    def candidate(source, age, checked_hours=None, **kwargs):
        meta = (
            {"liveness_checked_at": (NOW - timedelta(hours=checked_hours)).isoformat()}
            if checked_hours is not None
            else {}
        )
        return listing(
            source, age=age, first_seen_at=NOW - timedelta(days=100), meta=meta, **kwargs
        )

    old_inventory = candidate("greenhouse", 300)
    far_from_stale = candidate("workday", 20)
    near_stale = candidate(
        "workday",
        150,
        deadline=NOW + timedelta(days=1),
        deadline_confidence="explicit",
    )
    rolling_overdue = candidate("remoteok", 728)
    workday_overdue = candidate("workday", 196)
    retry = candidate("workday", 210, checked_hours=26)
    old_inventory.meta = {RATE_LIMIT_DEFERRED_AT: (NOW - timedelta(hours=1)).isoformat()}
    cooling_down = candidate("workday", 240, checked_hours=4)
    hidden = candidate("workday", 220, is_hidden=True)
    db_session.add_all(
        [
            old_inventory,
            far_from_stale,
            near_stale,
            rolling_overdue,
            workday_overdue,
            retry,
            cooling_down,
            hidden,
        ]
    )
    db_session.flush()
    queue = select_freshness_candidates(db_session, now=NOW, limit=4)
    assert [item.id for item in queue] == [
        near_stale.id,
        old_inventory.id,
        rolling_overdue.id,
        hidden.id,
    ]
    omitted = {}
    queue = select_freshness_candidates(db_session, now=NOW, limit=2, oldest_unselected=omitted)
    assert [item.id for item in queue] == [near_stale.id, old_inventory.id]
    assert omitted["remoteok"] == NOW - timedelta(hours=32)


def test_stale_destination_diagnostic_reports_only_opt_in_counts(db_session, capsys):
    from scripts.freshness_slo import diagnose_stale, report_diagnosis

    now = datetime.now(timezone.utc)
    marker = "https://private.example/diagnosis-fixture"

    def item(status, age=None, *, source="workday", hidden=False):
        row = listing(source, is_hidden=hidden)
        row.last_seen_at = now - timedelta(days=12)
        if age is not None:
            row.destination_facts = facts(row, status, now=now - timedelta(days=age))
        elif status is not None:
            row.destination_facts = {"status": status}
        return row

    without_facts = item(None)
    unrecognized = item(None, source=marker)
    db_session.add_all(
        [
            without_facts,
            item("unchecked"),
            item("unknown", 2),
            item("sign_in_required", 5),
            item("alive", 8),
            item("alive", 1),
            item("unknown", 2, hidden=True),
            unrecognized,
        ]
    )
    db_session.flush()
    db_session.execute(
        models.Opportunity.__table__.update()
        .where(models.Opportunity.id == without_facts.id)
        .values(destination_facts=None)
    )
    db_session.execute(
        models.Opportunity.__table__.update()
        .where(models.Opportunity.id == unrecognized.id)
        .values(destination_facts={"status": marker})
    )
    rows = diagnose_stale(db_session)
    assert next(row for row in rows if row["source"] == "workday") == {
        "source": "workday",
        "unchecked": 1,
        "alive": 1,
        "gone": 0,
        "unknown": 1,
        "sign_in_required": 1,
        "invalid": 0,
        "missing": 1,
        "other_status": 0,
        "never": 2,
        "under_3d": 1,
        "3_to_7d": 1,
        "over_7d": 1,
    }
    report_diagnosis(rows)
    output = capsys.readouterr().out
    assert "source=workday never=2 <3d=1 3-7d=1 >7d=1" in output
    assert "source=other" in output and "other_status=1" in output
    assert marker not in output


@pytest.mark.parametrize(
    "hours,state,reason",
    [
        (48, "fresh", None),
        (49, "unconfirmed", "verification"),
        (168, "unconfirmed", "verification"),
        (169, "stale", "verification"),
    ],
)
def test_public_freshness_boundaries(hours, state, reason):
    row = listing(age=hours)
    assert public_freshness(row, NOW) == (state, reason, row.last_seen_at)


def test_public_freshness_keeps_posting_confirmation_and_access_evidence_separate():
    row = listing("himalayas", age=53 * 24, posted_at=NOW - timedelta(days=54))
    assert public_freshness(row, NOW) == ("unconfirmed", "source_window", row.last_seen_at)
    row.destination_facts = facts(row, status="unknown", code=403)
    assert public_freshness(row, NOW) == ("unconfirmed", "access_blocked", row.last_seen_at)
    assert row.posted_at == NOW - timedelta(days=54)
    row.posted_at = NOW - timedelta(days=306)
    row.last_seen_at = NOW
    assert public_freshness(row, NOW) == ("stale", "age", NOW)
    row.posted_at = None
    row.last_seen_at = None
    assert public_freshness(row, NOW) == ("stale", "never_confirmed", None)


def test_slo_reports_both_denominators_and_exclusions(capsys):
    from scripts.freshness_slo import report

    rows = [
        dict(
            scope="source",
            key=key,
            visible=total,
            within=within,
            never=0,
            stale=0,
            target_hours=48,
            p50=None,
            p90=None,
            p99=None,
        )
        for key, total, within in (("ashby", 10, 8), ("himalayas", 20, 3), ("workday", 30, 4))
    ]
    report(rows)
    output = capsys.readouterr().out
    assert (
        "all_visible=60 verifiable_visible=10 excluded=50 within=8 within_target=80.00%" in output
    )
    for source in ("himalayas", "remoteok", "jobicy"):
        line = next(
            line for line in output.splitlines() if f"source={source}" in line and "SLO" in line
        )
        assert line.endswith("verifiable=no reason=rolling_window")


def test_list_and_detail_serialize_distinct_confirmation_dates(monkeypatch):
    from api import schemas

    monkeypatch.setattr(
        schemas, "public_freshness", lambda row, now=None: public_freshness(row, NOW)
    )
    posted = NOW - timedelta(days=55)
    first_found = NOW - timedelta(days=54)
    row = listing(
        "himalayas",
        age=53 * 24,
        posted_at=posted,
        first_seen_at=first_found,
        category="job",
        is_remote=True,
        is_hidden=False,
        deadline_confidence="unknown",
    )
    for schema in (schemas.OpportunityListItem, schemas.OpportunityDetail):
        data = schema.from_model(row)
        assert data.freshness == "unconfirmed" and data.freshness_reason == "source_window"
        assert data.target_after_hours == 240
        assert data.posted_at == posted
        assert data.first_seen_at == first_found
        assert data.last_verified_at == row.last_seen_at
