"""Transactional fixtures for the architect's throwaway PostgreSQL run."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import literal, select
from sqlalchemy.orm import Session

from core import models
from core.freshness import is_stale
from core.adapters import RawListing
from crawlers import runner
from crawlers.ashby import AshbyAdapter
from pipeline.expire import expire_missing_opportunities
from pipeline.retirement import (
    ats_board_token,
    ROLLING_WINDOW_SOURCES,
    ROLLING_WINDOW_TTL_DAYS,
    find_dead_boards,
    retire_dead_board_listings,
    retire_rolling_window_listings,
)


@pytest.fixture
def db_session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection) as session:
            yield session
        transaction.rollback()


@pytest.fixture
def board(db_session):
    token = f"audit-{uuid.uuid4().hex}"
    source = models.Source(slug=token, adapter_key="greenhouse", type="ats")
    company = models.Company(slug=token, name="Audit", ats_type="greenhouse", ats_board_id=token)
    db_session.add_all([source, company])
    db_session.flush()
    return source, company, token


def _opportunity(session, company, source, *, url=None, days=40):
    row = models.Opportunity(
        slug=uuid.uuid4().hex,
        company_id=company.id,
        title="Audit listing",
        apply_url=url
        or f"https://job-boards.greenhouse.io/{company.ats_board_id}/jobs/{uuid.uuid4().hex}",
        primary_source=source,
        last_seen_at=datetime.now(timezone.utc) - timedelta(days=days),
        status="active",
    )
    session.add(row)
    session.flush()
    return row


def _runs(session, board, states, *, hours=None):
    source, _, token = board
    now = datetime.now(timezone.utc)
    hours = hours or [24 * (len(states) - index - 1) for index in range(len(states))]
    for state, age in zip(states, hours):
        session.add(
            models.CrawlRun(
                source_id=source.id,
                started_at=now - timedelta(hours=age),
                finished_at=now - timedelta(hours=age),
                status="partial",
                log={
                    "board_token": token,
                    "board_state": state,
                    "http_status": 200 if state == "empty" else 404,
                },
            )
        )
    session.flush()


@pytest.mark.parametrize(
    "states,hours,closes",
    [
        (["not_found"] * 3, [48, 24, 0], True),
        (["not_found"] * 2, [48, 0], False),
        (["not_found", "error", "not_found"], [48, 24, 0], False),
        (["not_found"] * 3, [47, 24, 0], False),
        (["empty"] * 3, [48, 24, 0], True),
        (["not_found"] * 3, [120, 96, 72], False),
        (["not_found", None, "not_found"], [48, 24, 0], False),
        (["not_found", "not_found", "ok"], [48, 24, 0], False),
    ],
)
def test_dead_streak_guards_and_provenance(db_session, board, states, hours, closes):
    source, company, token = board
    dead = _opportunity(db_session, company, "greenhouse")
    aggregator = _opportunity(db_session, company, "unstop", url="https://unstop.com/audit")
    another_board = _opportunity(
        db_session, company, "greenhouse", url="https://job-boards.greenhouse.io/other/jobs/1"
    )
    merged = _opportunity(db_session, company, "greenhouse")
    unstop = models.Source(slug=uuid.uuid4().hex, adapter_key="unstop")
    db_session.add(unstop)
    db_session.flush()
    db_session.add(
        models.OpportunitySource(
            opportunity_id=merged.id, source_id=unstop.id, source_url=aggregator.apply_url
        )
    )
    # Previously populated empty boards retain their old SourceState timestamp.
    db_session.add(
        models.SourceState(
            source_id=source.id,
            page_key=token,
            last_content_hash="populated",
            last_crawled_at=datetime.now(timezone.utc) - timedelta(days=20),
        )
    )
    _runs(db_session, board, states, hours=hours)
    counts = retire_dead_board_listings(db_session)
    assert counts.get(f"greenhouse/{token}", 0) == int(closes)
    db_session.expire_all()
    assert (dead.closed_at is not None) == closes
    if closes:
        assert dead.meta["closed_reason"] == "dead_board"
    assert aggregator.closed_at is None
    assert another_board.closed_at is None
    assert merged.closed_at is None


def test_only_the_last_three_runs_count(db_session, board):
    _runs(db_session, board, ["error", "empty", "not_found", "empty"], hours=[72, 48, 24, 0])
    matches = [row for row in find_dead_boards(db_session) if row.token == board[2]]
    assert len(matches) == 1
    assert matches[0].state == "empty"


def test_dead_streak_holds_listings_verified_since_it_began(db_session, board):
    _, company, token = board
    now = datetime.now(timezone.utc)
    gone = _opportunity(db_session, company, "greenhouse")
    seen = _opportunity(db_session, company, "greenhouse", days=1)
    checked = _opportunity(db_session, company, "greenhouse")
    checked.destination_facts = {
        "status": "alive",
        "observation": {"http_status": 200},
        "checked_at": (now - timedelta(hours=1)).isoformat(),
    }
    _runs(db_session, board, ["not_found"] * 3, hours=[48, 24, 0])

    assert retire_dead_board_listings(db_session)[f"greenhouse/{token}"] == 1
    db_session.expire_all()
    assert gone.closed_at is not None
    assert seen.closed_at is None
    assert checked.closed_at is None


@pytest.mark.parametrize("source_key", sorted(ROLLING_WINDOW_TTL_DAYS))
@pytest.mark.parametrize(
    "status,age_days,close",
    [
        ("success", 0, True),
        ("partial", 0, True),
        ("failed", 0, False),
        ("success", 3, False),
        (None, 0, False),
    ],
)
def test_rolling_feed_soft_ages_without_hard_closure_even_during_outage(
    db_session, board, status, age_days, close, source_key
):
    _, company, _ = board
    ttl = ROLLING_WINDOW_TTL_DAYS[source_key]
    assert ROLLING_WINDOW_SOURCES == frozenset(ROLLING_WINDOW_TTL_DAYS)
    source = models.Source(slug=uuid.uuid4().hex, adapter_key=source_key)
    other = models.Source(slug=uuid.uuid4().hex, adapter_key="ashby")
    db_session.add_all([source, other])
    db_session.flush()
    stale = _opportunity(db_session, company, source_key, days=ttl + 10)
    fresh = _opportunity(db_session, company, source_key, days=ttl - 1)
    merged = _opportunity(db_session, company, source_key, days=ttl + 10)
    canonical_fresh = _opportunity(db_session, company, source_key, days=1)
    # A fresh company ATS board must not bypass the feed outage/TTL guards.
    db_session.add(
        models.SourceState(
            source_id=board[0].id, page_key=board[2], last_crawled_at=datetime.now(timezone.utc)
        )
    )
    db_session.add(
        models.OpportunitySource(
            opportunity_id=merged.id, source_id=other.id, seen_at=datetime.now(timezone.utc)
        )
    )
    if status is not None:
        seen = datetime.now(timezone.utc) - timedelta(days=age_days)
        db_session.add(
            models.CrawlRun(source_id=source.id, status=status, started_at=seen, finished_at=seen)
        )
    db_session.flush()
    expire_missing_opportunities(db_session)
    retire_rolling_window_listings(db_session)
    db_session.expire_all()
    assert stale.closed_at is None
    assert is_stale(stale)
    assert fresh.closed_at is None
    assert merged.closed_at is None
    assert canonical_fresh.closed_at is None


@pytest.mark.parametrize(
    "source_key,days,closes",
    [("himalayas", 45, False), ("himalayas", 61, True), ("remoteok", 31, True)],
)
@pytest.mark.parametrize("metadata", [None, {"keep": {"nested": True}}])
def test_source_ttl_and_closure_metadata(db_session, board, source_key, days, closes, metadata):
    _, company, _ = board
    source = models.Source(slug=uuid.uuid4().hex, adapter_key=source_key)
    db_session.add(source)
    db_session.flush()
    now = datetime.now(timezone.utc)
    db_session.add(
        models.CrawlRun(source_id=source.id, status="success", started_at=now, finished_at=now)
    )
    row = _opportunity(db_session, company, source_key, days=days)
    row.meta = metadata
    db_session.flush()
    retire_rolling_window_listings(db_session)
    db_session.expire_all()
    assert row.closed_at is None
    assert is_stale(row, now) == closes
    assert row.status == "active"
    assert row.meta == metadata


def test_relocated_old_rows_retire_only_after_complete_new_board_crawl(db_session, board):
    _, company, _ = board
    old = _opportunity(db_session, company, "greenhouse")
    unknown = _opportunity(
        db_session, company, "greenhouse", url="https://careers.example.org/job/1"
    )
    renamed = _opportunity(db_session, company, "ashby", url="https://jobs.ashbyhq.com/older/job-1")
    workday = _opportunity(
        db_session, company, "workday", url="https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/1"
    )
    unstop = models.Source(slug=uuid.uuid4().hex, adapter_key="unstop", type="aggregator")
    db_session.add(unstop)
    aggregator = _opportunity(db_session, company, "unstop")
    new_source = models.Source(slug=uuid.uuid4().hex, adapter_key="ashby")
    db_session.add(new_source)
    db_session.flush()
    company.ats_type, company.ats_board_id = "ashby", f"new-{company.slug}"
    new = _opportunity(db_session, company, "ashby", days=0)
    # An incomplete new board crawl does not advance SourceState.
    db_session.flush()
    expire_missing_opportunities(db_session)
    db_session.expire_all()
    assert old.closed_at is None
    assert unknown.closed_at is None
    for days in (1, 0):
        _board_run(db_session, new_source, company.ats_board_id, "success", 10, days=days)
    db_session.add(
        models.SourceState(
            source_id=new_source.id,
            page_key=company.ats_board_id,
            last_crawled_at=datetime.now(timezone.utc),
        )
    )
    db_session.flush()
    expire_missing_opportunities(db_session)
    db_session.expire_all()
    assert unknown.closed_at is not None
    assert old.closed_at is None
    assert renamed.closed_at is None
    assert workday.closed_at is None
    assert new.closed_at is None
    assert aggregator.closed_at is None


def test_unchanged_new_board_does_not_refresh_migrated_or_aggregator_rows(db_session, board):
    _, company, _ = board
    now = datetime.now(timezone.utc)
    old = _opportunity(db_session, company, "greenhouse")
    aggregator = _opportunity(db_session, company, "remoteok")
    source = models.Source(slug=uuid.uuid4().hex, adapter_key="ashby", crawl_tier=1)
    db_session.add(source)
    db_session.flush()
    company.ats_type, company.ats_board_id = "ashby", f"new-{company.slug}"
    current = _opportunity(db_session, company, "ashby", days=1)
    linked_company = models.Company(slug=uuid.uuid4().hex, name="Linked employer")
    db_session.add(linked_company)
    db_session.flush()
    linked = _opportunity(db_session, linked_company, "ashby", url="https://example.org/job/1")
    linked.closed_at = now - timedelta(days=1)
    unrelated = _opportunity(db_session, linked_company, "ashby", url="https://example.org/job/2")
    raws = []
    for row in (current, linked):
        raw = RawListing(
            source_slug="ashby",
            external_id=uuid.uuid4().hex,
            source_url=f"https://jobs.ashbyhq.com/{company.ats_board_id}/{row.slug}",
            content_hash="fixture",
            raw_payload={},
        )
        raws.append(raw)
        db_session.add(
            models.RawListing(
                source_id=source.id,
                external_id=raw.external_id,
                source_url=raw.source_url,
                content_hash=raw.content_hash,
                opportunity_id=row.id,
            )
        )
    db_session.add(
        models.SourceState(
            source_id=source.id,
            page_key=company.ats_board_id,
            last_content_hash=runner._board_fingerprint(raws),
            last_crawled_at=now - timedelta(hours=8),
        )
    )
    db_session.flush()
    old_seen, aggregator_seen, current_seen = (
        old.last_seen_at,
        aggregator.last_seen_at,
        current.last_seen_at,
    )
    result = runner.crawl_company_board(
        db_session, source, company, AshbyAdapter, prefetched=raws, prefetched_health="ok"
    )
    assert result["status"] == "success"
    db_session.expire_all()
    assert old.last_seen_at == old_seen
    assert aggregator.last_seen_at == aggregator_seen
    assert current.last_seen_at > current_seen
    assert linked.closed_at is None and linked.last_seen_at > now - timedelta(days=1)
    assert unrelated.last_seen_at < now - timedelta(days=1)
    expire_missing_opportunities(db_session)
    db_session.expire_all()
    assert old.closed_at is None


def _board_run(session, source, token, status, found, *, days=0):
    at = datetime.now(timezone.utc) - timedelta(days=days)
    session.add(
        models.CrawlRun(
            source_id=source.id,
            started_at=at,
            finished_at=at,
            status=status,
            listings_found=found,
            errors=0,
            log=(
                {"board_token": token, "coverage": {"status": "complete"}}
                if status == "success"
                else {"board_token": token, "board_state": "not_found", "http_status": 404}
            ),
        )
    )


@pytest.mark.parametrize("complete,closes", [(9, True), (4, False)])
def test_one_dead_board_does_not_hold_the_listings_of_the_boards_that_were_read(
    db_session, board, complete, closes
):
    """In December one 404 board kept about 8,000 vanished jobs open across a source."""
    source, company, token = board
    now = datetime.now(timezone.utc)
    others = []
    for name in ("dead", "short"):
        other = models.Company(
            slug=f"{name}-{token}",
            name=name,
            ats_type="greenhouse",
            ats_board_id=f"{name}-{token}",
        )
        db_session.add(other)
        db_session.flush()
        others.append(other)
    dead, short = others
    vanished = _opportunity(db_session, company, "greenhouse")
    still_listed = _opportunity(db_session, company, "greenhouse", days=0)
    unreadable = _opportunity(db_session, dead, "greenhouse")
    suspicious = _opportunity(db_session, short, "greenhouse")
    for row in (company, dead, short):
        db_session.add(
            models.SourceState(source_id=source.id, page_key=row.ats_board_id, last_crawled_at=now)
        )
    db_session.add(
        models.CrawlRun(
            source_id=source.id,
            started_at=now,
            finished_at=now,
            status="partial",
            log={"freshness_batch": True, "boards": 10, "boards_complete": complete},
        )
    )
    for days in range(5):
        _board_run(db_session, source, token, "success", 100, days=days)
        _board_run(
            db_session,
            source,
            dead.ats_board_id,
            "success" if days else "partial",
            100 if days else 0,
            days=days,
        )
        _board_run(
            db_session, source, short.ats_board_id, "success", 100 if days else 10, days=days
        )
    db_session.flush()

    expire_missing_opportunities(db_session)

    db_session.expire_all()
    assert (vanished.closed_at is not None) == closes
    if closes:
        assert vanished.meta["closed_reason"] == "absence"
    assert still_listed.closed_at is None
    assert unreadable.closed_at is None
    assert suspicious.closed_at is None


@pytest.mark.parametrize(
    "source,url,token",
    [
        ("greenhouse", "https://boards.greenhouse.io/Acme/jobs/1", "acme"),
        ("greenhouse", "https://job-boards.eu.greenhouse.io/acme/jobs/1", "acme"),
        ("greenhouse", "https://boards.greenhouse.io/embed/job_app?token=1", None),
        ("greenhouse", "https://careers.example.org/jobs/?gh_jid=1", None),
        ("lever", "https://jobs.eu.lever.co/acme/1", "acme"),
        ("ashby", "https://jobs.ashbyhq.com/Acme%20Labs/1", "acme labs"),
        ("smartrecruiters", "https://jobs.smartrecruiters.com/Acme/1-intern", "acme"),
        ("workable", "https://apply.workable.com/acme/j/ABC/", "acme"),
        ("workable", "https://apply.workable.com/j/ABC/apply", None),
        ("recruitee", "https://acme.recruitee.com/o/intern", "acme"),
        ("keka", "https://acme.keka.com/careers/jobdetails/1", "acme"),
        ("ashby", "https://boards.greenhouse.io/acme/jobs/1", None),
        ("workday", "https://acme.wd1.myworkdayjobs.com/Careers/job/1", "acme|wd1|careers"),
    ],
)
def test_board_named_by_a_listing_link(db_session, source, url, token):
    expression = ats_board_token(literal(url), literal(source))
    assert db_session.scalar(select(expression)) == token
