"""Pure checks for launch profile, public trust and collection rules."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api import account, middleware, trust
from api.for_you import eligibility_rank, preferred_location_rank
from api.funnel import FunnelEvent
from api.schemas import AccountUpdate
from core import models
from core.account_deletion import tombstone_account
from core.alert_relevance import eligibility_for
from core.cache import reset_l1_cache
from core.eligibility_facts import compare_student_requirements, student_match_state
from core.eligibility_profile import ELIGIBILITY_KEYS, reader_requirements
from core.opportunity_filters import (
    ELIGIBLE_EXPERIENCED_ONLY_META_KEY,
    collection_filters,
    open_opportunity_filters,
)

SHARED = json.loads(
    (
        Path(__file__).resolve().parents[2] / "frontend/lib/eligibility-comparison-fixtures.json"
    ).read_text(encoding="utf-8")
)
DETAILS = {
    "stage": "undergraduate",
    "degree": "bachelor",
    "work_authorization": ["IN", "SG"],
    "preferred_locations": ["Bengaluru"],
    "eligibility_mode": "hide_conflicts",
}


def reader_and_facts(case):
    data = {**SHARED["profile"], **case["details"]}
    user = models.User(
        id=uuid.uuid4(),
        college=data.pop("college"),
        graduation_year=data.pop("graduation_year"),
        field_profile=data,
    )
    return user, case["facts"]


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda case: case["name"])
def test_shared_eligibility_cases(case):
    user, facts = reader_and_facts(case)
    comparison = compare_student_requirements(
        facts,
        grad_year=user.graduation_year,
        campus=user.college,
        stage=user.field_profile["stage"],
        degree=user.field_profile["degree"],
        country=user.field_profile["country"],
        authorization=user.field_profile.get("work_authorization"),
    )
    assert student_match_state(comparison) == case["state"]
    for key, item in comparison.items():
        assert item["quote"] == (facts or {}).get(key, {}).get("evidence")


def test_legacy_preferences_clear_export_and_tombstone(monkeypatch):
    db = Mock()
    user = models.User(id=uuid.uuid4(), college="KIIT", graduation_year=2028)
    monkeypatch.setattr(account, "_build_account_me", lambda _, user: user)
    account.update_account_me(AccountUpdate(field_profile={**DETAILS, "country": "IN"}), db, user)
    for old in (
        {"interests": ["web"]},
        {"country": "SG"},
        {"stream": "engineering", "divisions": [], "interests": []},
    ):
        account.update_account_me(AccountUpdate(field_profile=old), db, user)
        assert {key: user.field_profile[key] for key in ELIGIBILITY_KEYS} == DETAILS
    db.execute.return_value.all.return_value = []
    db.execute.return_value.first.return_value = None
    db.scalars.return_value.all.return_value = []
    exported = account.export_account(Response(), db, user)["account"]
    assert exported["college"] == "KIIT"
    assert exported["graduation_year"] == 2028
    assert {key: exported["field_profile"][key] for key in ELIGIBILITY_KEYS} == DETAILS

    clear = AccountUpdate(
        college=None, graduation_year=None, field_profile=dict.fromkeys(ELIGIBILITY_KEYS)
    )
    account.update_account_me(clear, db, user)
    assert not reader_requirements(user)
    assert user.field_profile["country"] == "SG"
    assert all(user.field_profile[key] is None for key in ELIGIBILITY_KEYS)

    account.update_account_me(AccountUpdate(field_profile=DETAILS), db, user)
    user.college, user.graduation_year = "KIIT", 2028
    db.scalar.side_effect = [user, None, True]
    tombstone_account(db, user.id)
    assert user.field_profile is user.college is user.graduation_year is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("stage", "professional"),
        ("degree", "B.Tech"),
        ("work_authorization", ["QQ"]),
        ("work_authorization", ["IN"] * 13),
        ("preferred_locations", ["City"] * 11),
        ("preferred_locations", ["x" * 81]),
        ("eligibility_mode", "hide_unknown"),
    ],
)
def test_bad_details_are_rejected(key, value):
    with pytest.raises(ValidationError):
        AccountUpdate(field_profile={key: value})


def test_alerts_keep_existing_evidence_and_ignore_display_mode():
    for case in SHARED["cases"]:
        user, facts = reader_and_facts(case)
        user.field_profile["eligibility_mode"] = "stated_only"
        opportunity = models.Opportunity(eligibility_facts=facts, is_remote=True)
        result = eligibility_for(opportunity, user)
        assert result.excluded == (case["state"] == "conflict")


def test_rank_uses_stored_json_bounds_and_no_per_row_reads():
    user, _ = reader_and_facts(SHARED["cases"][0])
    ranked = eligibility_rank(reader_requirements(user))
    sql = str(
        select(models.Opportunity.id)
        .order_by(ranked)
        .limit(20)
        .compile(dialect=postgresql.dialect())
    )
    assert "ORDER BY CASE" in sql and "eligibility_facts" in sql
    assert " @> " in sql and " LIMIT " in sql.replace("\n", " ")
    assert "description_raw" not in sql and "~" not in sql and sql.count("SELECT") == 1
    assert (
        eligibility_rank(reader_requirements(models.User(field_profile={"country": "IN"}))) is None
    )


@pytest.mark.parametrize(
    "status,coverage,finished,age,refused,expected",
    [
        ("failed", "complete", True, 1, False, "disrupted"),
        ("partial", "partial", True, 1, False, "partial"),
        ("success", "partial", True, 1, False, "partial"),
        ("success", "complete", True, 1, True, "disrupted"),
        ("running", None, False, 1, False, "unknown"),
        ("running", None, False, 72, False, "disrupted"),
        ("success", "complete", True, 72, False, "disrupted"),
        ("success", "complete", True, 1, False, "working"),
        ("success", "unknown", True, 1, False, "working"),
        ("success", None, True, 1, False, "working"),
        ("success", "unknown", True, 72, False, "disrupted"),
        ("cancelled", "unknown", True, 1, False, "unknown"),
    ],
)
def test_source_state_is_independent_of_open_counts(
    status, coverage, finished, age, refused, expected
):
    now = datetime(2026, 12, 23, tzinfo=UTC)
    start = now - timedelta(hours=age)
    assert (
        trust.crawl_state(
            "workday",
            dict(
                status=status,
                coverage=coverage,
                batch=False,
                refused=refused,
                started_at=start,
                finished_at=start if finished else None,
            ),
            now,
        )
        == expected
    )
    assert trust.crawl_state("workday", None, now) == "unknown"


def test_trust_public_fields_and_slo_denominators():
    now = datetime(2026, 12, 23, tzinfo=UTC)
    counts = dict(
        workday=dict(open_listings=3, population=8, within=2),
        lever=dict(open_listings=8, population=10, within=7),
    )
    result = trust.build_summary(
        counts,
        {
            "workday": {
                "status": "partial",
                "coverage": None,
                "batch": True,
                "started_at": now,
                "finished_at": now,
                "last_completed_at": now,
                "refused": False,
                "board_refused": True,
                "boards": 368,
                "boards_complete": 33,
                "board_token": "secret-board",
                "log": "secret-error",
                "id": 123,
            }
        },
        now,
    ).model_dump_json()
    data = json.loads(result)
    assert "secret" not in result
    assert (
        data["open_listings"],
        data["freshness_population"],
        data["within_target"],
        data["unconfirmed"],
        data["target_population"],
        data["target_within"],
    ) == (11, 18, 9, 9, 10, 7)
    workday = next(source for source in data["sources"] if source["name"] == "Workday")
    assert set(workday) == {
        "name",
        "type",
        "covers",
        "open_listings",
        "last_completed_at",
        "boards_checked",
        "boards_total",
        "state",
        "limitation",
    }
    assert workday["state"] == "disrupted" and "refused" in workday["limitation"]
    assert (workday["boards_checked"], workday["boards_total"]) == (33, 368)
    lever = next(source for source in data["sources"] if source["name"] == "Lever")
    assert lever["state"] == "unknown" and lever["last_completed_at"] is None
    assert lever["boards_checked"] is lever["boards_total"] is None
    assert trust.build_summary(None, {}, now).open_listings is None
    assert all(
        source.open_listings is None for source in trust.build_summary(None, {}, now).sources
    )


def test_trust_cache_and_authorized_for_you_separation(monkeypatch):
    reset_l1_cache()
    monkeypatch.setattr(middleware, "get_redis", lambda: None)
    app = FastAPI()
    app.add_middleware(middleware.ReadCacheMiddleware)
    app.add_middleware(middleware.PrivateCacheMiddleware)
    seen = []

    @app.get("/for-you")
    @app.get("/trust")
    def handler(request: Request):
        seen.append(request.url.path)
        return {"viewer": request.headers.get("authorization")}

    with TestClient(app) as client:
        first = client.get("/for-you")
        assert first.json() == {"viewer": None}
        for bearer in ("Bearer test-account-one", "Bearer test-account-two"):
            response = client.get("/for-you", headers={"Authorization": bearer})
            assert response.json() == {"viewer": bearer}
            assert response.headers["Cache-Control"] == "private, no-store"
        assert client.get("/for-you").json() == {"viewer": None}
        for _ in range(2):
            response = client.get("/trust", headers={"X-Aspirova-Snapshot": "1"})
            assert "s-maxage=3600" in response.headers["Cache-Control"]
        assert seen == ["/for-you", "/for-you", "/for-you", "/trust"]
    reset_l1_cache()


@pytest.mark.parametrize(
    "selection,uses",
    [
        ("summer_2027", "search_tsv"),
        ("machine_learning", "search_tsv"),
        ("open_hackathon", "registration_end_epoch"),
    ],
)
def test_collection_query_uses_structured_or_indexed_evidence(selection, uses):
    query = select(models.Opportunity.id).where(*collection_filters(selection)).limit(20)
    compiled = query.compile(dialect=postgresql.dialect())
    assert uses in str(compiled) or uses in compiled.params.values()
    assert "description_raw" not in str(compiled)


def test_collection_funnel_only_accepts_matching_event_and_slug():
    slug = "upcoming-hackathons"
    assert FunnelEvent(event="collection_visit", source=slug).source == slug
    for event, source in (
        ("collection_visit", "direct"),
        ("collection_visit", "arbitrary"),
        ("landing", slug),
        ("collection_source_click", slug),
    ):
        with pytest.raises(ValidationError):
            FunnelEvent(event=event, source=source)


@pytest.mark.parametrize(
    "checked,total,expected",
    [
        (290, 300, "working"),
        (285, 300, "working"),
        (284, 300, "partial"),
        (150, 300, "partial"),
        (149, 300, "disrupted"),
        (33, 368, "disrupted"),
        (None, None, "partial"),
    ],
)
def test_batch_state_uses_completion_share_even_when_requests_are_refused(checked, total, expected):
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert (
        trust.crawl_state(
            "workday",
            {
                "batch": True,
                "status": "partial",
                "coverage": None,
                "started_at": now,
                "finished_at": now,
                "boards_complete": checked,
                "boards": total,
                "refused": True,
                "board_refused": True,
            },
            now,
        )
        == expected
    )


def test_trust_queries_only_recent_runs_and_counts_throttling_as_refusal():
    db = Mock()
    db.execute.return_value.mappings.return_value = []
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert trust._crawl_evidence(db, now) == {}
    compiled = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert list(compiled.params.values()).count(now - timedelta(days=30)) == 2
    assert any(
        isinstance(value, (list, tuple)) and set(value) == {"401", "403", "429"}
        for value in compiled.params.values()
    )


@pytest.mark.parametrize("failed_query", ["_listing_counts", "_crawl_evidence"])
def test_trust_query_failure_is_not_cached_and_recovers(monkeypatch, failed_query):
    reset_l1_cache()
    monkeypatch.setattr(trust, "_listing_counts", lambda _db: {})
    monkeypatch.setattr(trust, "_crawl_evidence", lambda _db, _now: {})
    original = getattr(trust, failed_query)

    def fail(*_):
        raise SQLAlchemyError("private database error")

    monkeypatch.setattr(trust, failed_query, fail)
    monkeypatch.setattr(middleware, "get_redis", lambda: None)
    app = FastAPI()
    app.include_router(trust.router)
    app.add_middleware(middleware.ReadCacheMiddleware)
    app.dependency_overrides[trust.get_db] = lambda: Mock()
    headers = {"X-Aspirova-Snapshot": "1"}
    with TestClient(app) as client:
        response = client.get("/trust", headers=headers)
        assert response.status_code == 503
        assert response.headers["Cache-Control"] == "no-store"
        assert "private database error" not in response.text
        assert "X-Cache" not in response.headers
        monkeypatch.setattr(trust, failed_query, original)
        response = client.get("/trust", headers=headers)
        assert response.status_code == 200 and response.headers["X-Cache"] == "MISS"
        assert client.get("/trust", headers=headers).headers["X-Cache"] == "HIT"
    reset_l1_cache()


def test_location_rank_uses_bounded_literal_case_insensitive_terms():
    terms = [case["term"] for case in SHARED["preferred_location_cases"]]
    query = select(models.Opportunity.id).order_by(
        preferred_location_rank(terms + ["x"] * 6 + ["omitted"])
    )
    compiled = query.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "opportunities.location" in sql and "ESCAPE '/'" in sql
    assert "lower(" in sql or "ILIKE" in sql
    assert "City/%/_//" in compiled.params.values()
    assert "omitted" not in compiled.params.values()
    assert "WHERE" not in sql
    reader = models.User(field_profile={"country": "IN", "preferred_locations": ["Bengaluru"]})
    assert reader_requirements(reader) == {}


def test_open_count_matches_the_shared_rule_without_reading_metadata_again(engine):
    query = Mock()
    query.execute.return_value.mappings.return_value = []
    trust._listing_counts(query)
    compiled = str(query.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    counted = compiled.split("FROM opportunities")[0]
    assert "opportunities.meta" not in counted, "each metadata read unpacks every listing"

    now = datetime.now(UTC)
    with Session(engine) as db:
        source = f"trust-{uuid.uuid4().hex[:8]}"
        for number, (seen, extra) in enumerate(
            (
                (now, {}),
                (now - timedelta(days=60), {}),
                (now, {"closed_at": now}),
                (now, {"is_hidden": True}),
                (now, {"meta": {ELIGIBLE_EXPERIENCED_ONLY_META_KEY: True}}),
            )
        ):
            db.add(
                models.Opportunity(
                    slug=f"{source}-{number}",
                    apply_url=f"https://example.com/{source}-{number}",
                    title="Software Engineer",
                    title_normalized="software engineer",
                    category="job",
                    primary_source=source,
                    status="active",
                    first_seen_at=seen,
                    last_seen_at=seen,
                    **extra,
                )
            )
        db.flush()
        counts = trust._listing_counts(db)[source]
        shared = db.scalar(
            select(func.count())
            .select_from(models.Opportunity)
            .where(models.Opportunity.primary_source == source, *open_opportunity_filters())
        )
        db.rollback()
    assert (counts["population"], counts["open_listings"]) == (2, 1)
    assert counts["open_listings"] == shared
