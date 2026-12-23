import inspect
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Date, and_, case, cast, event, func, not_, or_, select, update
from sqlalchemy.orm import Session

from api import feed, middleware, trending
from api.deps import get_db
from api.main import app
from api.opportunity_loading import opportunity_list_load_options
from api.schemas import FeedResponse, OpportunityListItem
from core import models
from core.opportunity_filters import (
    EARLY_CAREER_TITLE_PATTERNS,
    ROLE_TERMS,
    SENIOR_TITLE_PATTERN,
    STALE_AFTER_DAYS,
    experience_filters,
    role_match_expression,
    student_rank_expression,
)
from tests.landing_reference import legacy_landing_feed_rows


@pytest.fixture
def landing_parity_rows(db_session, monkeypatch):
    """Ties, skewed companies/sources, legacy ranks and real visibility filters."""
    suffix = uuid.uuid4().hex
    now = datetime.now(UTC)
    companies = [
        models.Company(
            slug=f"parity-co-{suffix}-{i}",
            name=f"Parity {i}",
            logo_url=f"https://example.org/{i}.png" if i % 5 < 3 else None,
            prestige_rank=i if i % 3 == 0 else None,
            global_rank=i if i % 7 == 0 else None,
        )
        for i in range(20)
    ]
    rows = []
    for i in range(240):
        row = models.Opportunity(
            slug=f"parity-{suffix}-{i}",
            title=["Software Intern", "Senior Engineer", "Graduate Analyst", "Staff Accountant"][
                i % 4
            ],
            category="internship" if i % 4 == 0 else "job",
            company=companies[0 if i % 3 == 0 else i % 20] if i % 17 else None,
            primary_source=["greenhouse", "lever", "unstop", None][i % 4],
            country=["IN", "US", None][i % 3],
            is_remote=i % 2 == 0,
            apply_url=f"https://example.org/{i}",
            status="closed" if i % 19 == 0 else "active",
            first_seen_at=now - timedelta(days=400 if i % 23 == 0 else 2),
            last_seen_at=now - timedelta(hours=i % 7),
            closed_at=now - timedelta(days=1) if i % 29 == 0 else None,
            deadline=now - timedelta(days=1) if i % 31 == 0 else None,
            is_hidden=i % 37 == 0,
            meta={
                "eligible_experienced_only": i % 41 == 0,
                "eligibility": ["School Students"] if i % 43 == 0 else ["Undergraduate"],
            },
            eligibility_facts=(
                None
                if i % 3 == 0
                else {
                    "grad_years": {"value": [2026 + i % 3]},
                    "stages": {"value": ["undergraduate" if i % 2 else "postgraduate"]},
                    "remote_regions": {"value": ["IN", "APAC"] if i % 2 else ["US"]},
                    "visa_sponsorship": {"value": i % 2 == 0},
                }
            ),
        )
        rows.append(row)
    db_session.add_all(rows)
    db_session.flush()
    db_session.execute(
        update(models.Opportunity)
        .where(models.Opportunity.id.in_([row.id for row in rows[::3]]))
        .values(role_rank=None)
    )
    original = feed.exclude_stale_opportunities
    monkeypatch.setattr(
        feed,
        "exclude_stale_opportunities",
        lambda: and_(original(), models.Opportunity.id.in_([row.id for row in rows])),
    )
    return rows


@pytest.mark.parametrize(
    "params",
    [
        {"sort": "recent", "kind": "roles", "prefer_country": "IN"},
        {"sort": "student", "remote": True},
        {"sort": "deadline", "students": True},
        {"sort": "pay"},
        {"sort": "prize", "status": "closed"},
    ],
)
def test_feed_narrow_page_matches_wide_query(db_session, landing_parity_rows, params):
    kwargs = {
        key: parameter.default.default
        for key, parameter in inspect.signature(feed.get_feed).parameters.items()
        if key != "db"
    }
    limit = 3
    kwargs.update(params, limit=limit)
    base_filters = feed._feed_filters(
        **{key: kwargs[key] for key in inspect.signature(feed._feed_filters).parameters}
    )
    is_closed = case((feed.listing_closed(), 1), else_=0)
    posted_at = feed.effective_posted_at()
    posted_day = cast(func.timezone("UTC", posted_at), Date)
    sort = kwargs["sort"]
    source_rank = feed._source_rank(sort, posted_at, posted_day)
    ordering = feed._feed_ordering(
        sort=sort,
        kind=kwargs["kind"],
        prefer_country=kwargs["prefer_country"],
        student_first=kwargs["students"] if kwargs["students"] is not None else sort == "student",
        is_closed=is_closed,
        posted_at=posted_at,
        posted_day=posted_day,
        source_rank=source_rank,
    )
    columns = [
        models.Opportunity,
        func.count().over().label("total_count"),
        func.count().filter(is_closed == 0).over().label("open_count"),
    ]
    if source_rank is not None:
        columns.append(source_rank)
    reference = (
        select(*columns)
        .options(*opportunity_list_load_options())
        .where(*base_filters)
        .order_by(*ordering)
    )
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    connection = db_session.connection()
    past_end = len(landing_parity_rows) + 1
    for page in (1, 2, past_end):
        kwargs["page"] = page
        statements.clear()
        event.listen(connection, "before_cursor_execute", capture)
        try:
            actual = feed.get_feed(**kwargs, db=db_session)
        finally:
            event.remove(connection, "before_cursor_execute", capture)

        rows = db_session.execute(reference.offset((page - 1) * limit).limit(limit)).unique().all()
        expected = FeedResponse(
            items=[OpportunityListItem.from_model(row.Opportunity) for row in rows],
            total=rows[0].total_count if rows else 0,
            open_total=rows[0].open_count if rows else 0,
            page=page,
            limit=limit,
        )
        assert actual.model_dump_json() == expected.model_dump_json()
        assert len(statements) == (2 if rows else 1)
        projection = statements[0].split("\nfrom opportunities", 1)[0]
        for column in ("summary", "meta", "destination_facts", "description_raw"):
            assert f"opportunities.{column}" not in projection
        assert (" as source_rank" in projection) == (source_rank is not None)
        assert "join companies" not in statements[0]
        assert bool(actual.items) == (page != past_end)
        if page == past_end:
            assert actual.total == actual.open_total == 0


@pytest.mark.parametrize("limit", [1, 5, 24, 100])
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"prefer_country": "IN"},
        {"students": True},
        {"students": False},
        {"kind": "roles"},
        {"scope": "domestic", "country": "IN", "remote_abroad": True},
        {"remote": True},
        {"grad_year": 2027, "stage": ["undergraduate"]},
        {"grad_year": 2027, "stage": ["undergraduate"], "eligibility_stated": True},
        {"visa": "needs", "country": "IN"},
    ],
)
def test_landing_old_new_query_parity(db_session, monkeypatch, landing_parity_rows, params, limit):
    defaults = {
        key: parameter.default.default
        for key, parameter in inspect.signature(feed.get_feed).parameters.items()
        if key != "db"
    }
    kwargs = {**defaults, "prefer_logos": True, "limit": limit, **params, "db": db_session}
    actual = feed.get_feed(**kwargs)
    monkeypatch.setattr(feed, "landing_feed_rows", legacy_landing_feed_rows)
    expected = feed.get_feed(**kwargs)
    ids = {row.slug: row.id for row in landing_parity_rows}
    assert [ids[item.slug] for item in actual.items] == [ids[item.slug] for item in expected.items]
    assert actual.model_dump() == expected.model_dump()  # all fields and exact counts


@pytest.mark.parametrize("pool", ["scarce", "all_famous", "no_famous", "no_logos"])
def test_landing_old_new_quota_edge_parity(db_session, monkeypatch, landing_parity_rows, pool):
    companies = {row.company.id: row.company for row in landing_parity_rows if row.company}
    for index, company in enumerate(companies.values()):
        if pool in {"scarce", "no_logos"} and (pool == "no_logos" or index > 1):
            company.logo_url = None
        if pool in {"all_famous", "no_famous"}:
            company.prestige_rank = 1 if pool == "all_famous" else None
            company.global_rank = None
    db_session.flush()
    test_landing_old_new_query_parity(
        db_session, monkeypatch, landing_parity_rows, {"prefer_country": "IN"}, 24
    )


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def client(db_session: Session, monkeypatch):
    monkeypatch.setattr(middleware, "get_redis", lambda: None)
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def logo_feed_rows(db_session: Session, monkeypatch):
    suffix = uuid.uuid4().hex
    now = datetime.now(UTC)
    rows = []
    names = [
        "blank",
        "favicon",
        "other-first",
        "other-second",
        "prestige",
        "other-third",
        "forbes",
        "other-fourth",
        "both",
        "independent",
        "famous-last",
    ]
    for index, name in enumerate(names):
        company = None
        if name != "independent":
            company = models.Company(
                slug=f"logo-feed-company-{name}-{suffix}",
                name=name,
                domain=f"{suffix}.example" if name == "favicon" else None,
                logo_url=(
                    f"https://example.com/{name}.png" if name not in {"blank", "favicon"} else None
                ),
                prestige_rank=(
                    index if name in {"blank", "prestige", "both", "famous-last"} else None
                ),
                global_rank=1 if name in {"favicon", "forbes", "both"} else None,
            )
        row = models.Opportunity(
            slug=f"logo-feed-{name}-{suffix}",
            title="Software Intern",
            company=company,
            category="internship",
            location=suffix,
            country="IN",
            primary_source="greenhouse",
            apply_url=f"https://example.com/{suffix}/{name}",
            status="active",
            first_seen_at=now,
            last_seen_at=now - timedelta(minutes=index),
            deadline=now + timedelta(days=index + 1),
        )
        db_session.add(row)
        rows.append(row)
    db_session.flush()
    # Keep this endpoint request unfiltered while isolating its candidate set.
    monkeypatch.setattr(
        feed,
        "exclude_stale_opportunities",
        lambda: models.Opportunity.id.in_([row.id for row in rows]),
    )
    return rows


@pytest.mark.parametrize(
    "limit,expected",
    [
        (1, [4]),
        (3, [4, 2, 6]),
        (5, [4, 2, 6, 3, 8]),
        (6, [4, 2, 6, 3, 8, 5]),
        (100, [4, 2, 6, 3, 8, 5, 10, 7]),
    ],
)
def test_feed_logo_preference_excludes_logoless_and_interleaves_famous(
    client, logo_feed_rows, limit, expected
):
    params = {"kind": "roles", "limit": 100}
    original = client.get("/feed", params=params)
    preferred = client.get("/feed", params={**params, "prefer_logos": "true", "limit": limit})
    assert original.status_code == preferred.status_code == 200
    original_body, preferred_body = original.json(), preferred.json()
    original_items = original_body["items"]
    assert [item["slug"] for item in original_items] == [row.slug for row in logo_feed_rows]
    assert [item["slug"] for item in preferred_body["items"]] == [
        logo_feed_rows[index].slug for index in expected
    ]
    assert all(item["company"]["logo_url"] is not None for item in preferred_body["items"])
    assert original_body["total"] == original_body["open_total"] == 11
    assert preferred_body["total"] == preferred_body["open_total"] == 8


@pytest.mark.parametrize("has_famous", [False, True])
def test_feed_logo_preference_uses_all_available_famous(
    client, db_session, logo_feed_rows, has_famous
):
    for index in ([6, 8, 10] if has_famous else [4, 6, 8, 10]):
        logo_feed_rows[index].company.prestige_rank = None
        logo_feed_rows[index].company.global_rank = None
    db_session.flush()
    response = client.get("/feed", params={"prefer_logos": "true", "limit": 8})
    assert response.status_code == 200
    expected = [4, 2, 3, 5, 6, 7, 8, 10] if has_famous else [2, 3, 4, 5, 6, 7, 8, 10]
    assert [item["slug"] for item in response.json()["items"]] == [
        logo_feed_rows[index].slug for index in expected
    ]


def test_feed_keeps_more_famous_already_in_natural_page(client, db_session, logo_feed_rows):
    for index in [2, 3]:
        logo_feed_rows[index].company.global_rank = 100
    db_session.flush()
    response = client.get("/feed", params={"prefer_logos": "true", "limit": 6})
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()["items"]] == [
        logo_feed_rows[index].slug for index in [2, 5, 3, 7, 4, 6]
    ]


def test_feed_famous_selection_preserves_source_diversity_order(client, db_session, logo_feed_rows):
    logo_feed_rows[4].primary_source = "lever"
    logo_feed_rows[4].last_seen_at = datetime.now(UTC) - timedelta(days=1)
    db_session.flush()
    response = client.get("/feed", params={"prefer_logos": "true", "limit": 6})
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()["items"]] == [
        logo_feed_rows[index].slug for index in [4, 2, 6, 3, 8, 5]
    ]


def test_feed_logo_preference_returns_fewer_when_only_one_logo(client, db_session, logo_feed_rows):
    for index, row in enumerate(logo_feed_rows):
        if row.company is not None and index != 4:
            row.company.logo_url = None
    db_session.flush()
    response = client.get("/feed", params={"prefer_logos": "true", "limit": 6})
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()["items"]] == [logo_feed_rows[4].slug]
    assert response.json()["total"] == response.json()["open_total"] == 1


@pytest.mark.parametrize(
    "params",
    [
        {"page": 2, "limit": 2},
        {"sort": "recent"},
        {"sort": "deadline"},
        {"category": "internship"},
        {"remote": "false"},
        {"country": "IN"},
        {"part_time": "false"},
    ],
)
def test_feed_logo_preference_ignores_other_views(client, logo_feed_rows, params):
    original = client.get("/feed", params=params)
    preferred = client.get("/feed", params={**params, "prefer_logos": "true"})
    assert original.status_code == preferred.status_code == 200
    assert original.json() == preferred.json()


@pytest.fixture
def diverse_landing_rows(db_session, monkeypatch):
    suffix = uuid.uuid4().hex
    now = datetime.now(UTC)
    companies = {}
    opportunities = []
    for company_index, (name, count, famous) in enumerate(
        [
            ("leader", 20, True),
            ("famous-b", 3, True),
            ("famous-c", 3, True),
            ("famous-d", 3, True),
            ("other-a", 20, False),
            ("other-b", 3, False),
            ("other-c", 3, False),
        ]
    ):
        company = models.Company(
            slug=f"diverse-{name}-{suffix}",
            name=name,
            logo_url=f"https://example.com/{suffix}/{name}.png",
            global_rank=company_index + 1 if famous else None,
        )
        companies[name] = company
        for index in range(count):
            seen_at = now - timedelta(minutes=len(opportunities))
            row = models.Opportunity(
                slug=f"diverse-{name}-{index}-{suffix}",
                title="Software Intern",
                company=company,
                category="internship",
                primary_source="greenhouse",
                apply_url=f"https://example.com/{suffix}/{name}/{index}",
                status="active",
                first_seen_at=now,
                last_seen_at=seen_at,
            )
            db_session.add(row)
            opportunities.append(row)
    db_session.flush()
    db_session.add_all(
        models.OpportunityViewCount(opportunity_id=row.id, views=10_000 - index)
        for index, row in enumerate(opportunities)
    )
    db_session.flush()
    for module in [feed, trending]:
        monkeypatch.setattr(
            module,
            "exclude_stale_opportunities",
            lambda: models.Opportunity.id.in_([row.id for row in opportunities]),
        )
    return companies


@pytest.mark.parametrize("path", ["/feed", "/trending"])
@pytest.mark.parametrize("limit", [2, 5, 8, 12])
@pytest.mark.parametrize("all_famous", [False, True])
def test_landing_caps_dominant_company_and_spaces_items_before_famous_quota(
    client, db_session, diverse_landing_rows, path, limit, all_famous
):
    companies = diverse_landing_rows
    if all_famous:
        for company in companies.values():
            company.prestige_rank = 1
        db_session.flush()
    params = {"prefer_logos": "true", "limit": limit}
    response = client.get(path, params=params)
    assert response.status_code == 200
    items = response.json()["items"]
    company_slugs = [item["company"]["slug"] for item in items]
    counts = Counter(company_slugs)
    famous = {
        company.slug
        for company in companies.values()
        if company.prestige_rank is not None or company.global_rank is not None
    }
    assert len(items) == limit
    assert counts[companies["leader"].slug] <= 2
    assert max(counts.values()) <= 2
    assert all(left != right for left, right in zip(company_slugs, company_slugs[1:]))
    assert sum(slug in famous for slug in company_slugs) >= (limit + 1) // 2
    assert all(item["company"]["logo_url"] is not None for item in items)
    assert client.get(path, params=params).json() == response.json()


@pytest.mark.parametrize("path", ["/feed", "/trending"])
@pytest.mark.parametrize("other_name,expected_other", [("other-a", 4), ("other-b", 3)])
def test_landing_relaxes_company_cap_only_to_fill_short_candidates(
    client, db_session, diverse_landing_rows, path, other_name, expected_other
):
    companies = diverse_landing_rows
    for name, company in companies.items():
        if name not in {"leader", other_name}:
            company.logo_url = None
    db_session.flush()
    response = client.get(path, params={"prefer_logos": "true", "limit": 8})
    assert response.status_code == 200
    company_slugs = [item["company"]["slug"] for item in response.json()["items"]]
    counts = Counter(company_slugs)
    assert len(company_slugs) == 8
    assert counts[companies[other_name].slug] == expected_other
    assert counts[companies["leader"].slug] == 8 - expected_other
    repeats = sum(left == right for left, right in zip(company_slugs, company_slugs[1:]))
    assert repeats == max(0, 2 * max(counts.values()) - len(company_slugs) - 1)


@pytest.mark.parametrize("path", ["/feed", "/trending"])
def test_landing_applies_company_cap_before_reserving_famous(
    client, db_session, diverse_landing_rows, path
):
    companies = diverse_landing_rows
    for name, company in companies.items():
        if name != "leader":
            company.global_rank = None
    db_session.flush()
    response = client.get(path, params={"prefer_logos": "true", "limit": 8})
    assert response.status_code == 200
    counts = Counter(item["company"]["slug"] for item in response.json()["items"])
    assert sum(counts.values()) == 8
    assert counts[companies["leader"].slug] == 2
    assert max(counts.values()) <= 2


@pytest.mark.parametrize("path", ["/feed", "/trending"])
def test_company_cap_is_opt_in(client, diverse_landing_rows, path):
    response = client.get(path, params={"limit": 8})
    assert response.status_code == 200
    assert [item["company"]["slug"] for item in response.json()["items"]] == [
        diverse_landing_rows["leader"].slug
    ] * 8


def test_company_spacing_looks_ahead_to_avoid_a_duplicate_tail():
    from types import SimpleNamespace

    from api.landing import _separate_companies

    rows = [SimpleNamespace(Opportunity=SimpleNamespace(company_id=value)) for value in "ABACC"]
    assert [row.Opportunity.company_id for row in _separate_companies(rows)] == list("ABCAC")


def test_promoted_surfaces_exclude_stale_rows_but_detail_remains_reachable(
    client: TestClient,
    db_session: Session,
) -> None:
    suffix = uuid.uuid4().hex
    term = f"stalepromoted{suffix}"
    location_token = f"StalePromotedville-{suffix}"
    now = datetime.now(UTC)
    company = models.Company(
        slug=f"stale-promoted-company-{suffix}",
        name=f"Stale Promoted Company {suffix}",
    )
    stale = models.Opportunity(
        slug=f"stale-promoted-stale-{suffix}",
        title=f"{term} stale role",
        company=company,
        category="job",
        location=location_token,
        apply_url=f"https://example.com/stale-promoted/stale/{suffix}",
        posted_at=now - timedelta(days=STALE_AFTER_DAYS + 1),
        deadline=None,
        status="active",
        first_seen_at=now,
        last_seen_at=now,
    )
    old_with_future_deadline = models.Opportunity(
        slug=f"stale-promoted-future-deadline-{suffix}",
        title=f"{term} old role with future deadline",
        company=company,
        category="job",
        location=location_token,
        apply_url=f"https://example.com/stale-promoted/future/{suffix}",
        posted_at=now - timedelta(days=STALE_AFTER_DAYS + 1),
        deadline=now + timedelta(days=10),
        status="active",
        first_seen_at=now,
        last_seen_at=now,
    )
    unknown_posted_at = models.Opportunity(
        slug=f"stale-promoted-null-posted-at-{suffix}",
        title=f"{term} null posted_at role",
        company=company,
        category="job",
        location=location_token,
        apply_url=f"https://example.com/stale-promoted/null-posted-at/{suffix}",
        posted_at=None,
        deadline=None,
        status="active",
        first_seen_at=now,
        last_seen_at=now,
    )
    recent = models.Opportunity(
        slug=f"stale-promoted-recent-{suffix}",
        title=f"{term} recent role",
        company=company,
        category="job",
        location=location_token,
        apply_url=f"https://example.com/stale-promoted/recent/{suffix}",
        posted_at=now - timedelta(days=30),
        deadline=None,
        status="active",
        first_seen_at=now,
        last_seen_at=now,
    )
    db_session.add_all([company, stale, old_with_future_deadline, unknown_posted_at, recent])
    db_session.flush()

    feed = client.get("/feed", params={"location": location_token, "limit": 10})
    search = client.get("/search", params={"q": term, "limit": 10})
    for_you = client.get(
        "/for-you",
        params={"terms": term, "categories": "job", "limit": 10},
    )
    detail = client.get(f"/opportunity/{stale.slug}")

    assert feed.status_code == 200
    assert search.status_code == 200
    assert for_you.status_code == 200
    expected_promoted_slugs = {
        old_with_future_deadline.slug,
        unknown_posted_at.slug,
        recent.slug,
    }
    assert feed.json()["total"] == 3
    assert {item["slug"] for item in feed.json()["items"]} == expected_promoted_slugs
    assert search.json()["total"] == 3
    assert {item["slug"] for item in search.json()["items"]} == expected_promoted_slugs
    assert for_you.json()["total"] == 3
    assert {item["slug"] for item in for_you.json()["items"]} == expected_promoted_slugs
    assert detail.status_code == 200
    assert detail.json()["slug"] == stale.slug
    assert detail.json()["is_stale"] is True

    current_detail = client.get(f"/opportunity/{old_with_future_deadline.slug}")
    null_posted_at_detail = client.get(f"/opportunity/{unknown_posted_at.slug}")

    assert current_detail.status_code == 200
    assert current_detail.json()["is_stale"] is False
    assert null_posted_at_detail.status_code == 200
    assert null_posted_at_detail.json()["is_stale"] is False


@pytest.mark.parametrize("sort", ["student", "recent", "deadline"])
def test_feed_totals_exclude_closed_rows_immediately(
    client: TestClient, db_session: Session, sort: str
) -> None:
    suffix = uuid.uuid4().hex
    location_token = f"OpenCountville-{suffix}"
    now = datetime.now(UTC)
    listings = []
    for state, fields in [
        ("open", {}),
        ("future-deadline", {"deadline": now + timedelta(days=5)}),
        ("closed", {"closed_at": now - timedelta(days=1)}),
        ("past-deadline", {"deadline": now - timedelta(days=1)}),
    ]:
        listings.append(
            models.Opportunity(
                slug=f"feed-open-count-{state}-{suffix}",
                title=f"Open count {state} role",
                category="job",
                location=location_token,
                apply_url=f"https://example.com/feed-open-count/{state}/{suffix}",
                status="active",
                first_seen_at=now,
                last_seen_at=now,
                **fields,
            )
        )
    db_session.add_all(listings)
    db_session.flush()

    slugs = []
    for page in range(1, 3):
        response = client.get(
            "/feed",
            params={"location": location_token, "sort": sort, "limit": 1, "page": page},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert body["open_total"] == 2
        assert body["page"] == page
        assert body["limit"] == 1
        assert len(body["items"]) == 1
        slugs.append(body["items"][0]["slug"])

    assert set(slugs) == {listing.slug for listing in listings[:2]}

    empty = client.get(
        "/feed",
        params={"location": location_token, "sort": sort, "limit": 1, "page": 3},
    )
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["total"] == 0
    assert empty.json()["open_total"] == 0


@pytest.mark.parametrize("sort", ["student", "recent", "deadline"])
def test_prefer_country_reorders_without_filtering_or_promoting_closed_rows(
    client: TestClient,
    db_session: Session,
    sort: str,
) -> None:
    suffix = uuid.uuid4().hex
    location = f"CountryPreference-{suffix}"
    now = datetime.now(UTC)
    rows = {}
    for index, (name, country, remote, closed) in enumerate(
        [
            ("foreign-remote", "US", True, False),
            ("foreign-office", "US", False, False),
            ("global-null", None, True, False),
            ("global-blank", "", True, False),
            ("local", "IN", False, False),
            ("closed-local", "IN", False, True),
        ]
    ):
        row = models.Opportunity(
            slug=f"preferred-{name}-{suffix}",
            title="Software Engineer",
            category="job",
            location=location,
            country=country,
            is_remote=remote,
            apply_url=f"https://example.com/preferred/{name}/{suffix}",
            primary_source="greenhouse",
            status="active",
            first_seen_at=now,
            last_seen_at=now - timedelta(minutes=index),
            # "recent" orders by posting time (S-07) and "student" by last_seen_at;
            # give both the same order so the buckets are what this test compares.
            posted_at=now - timedelta(minutes=index),
            deadline=now + timedelta(days=index + 1),
            closed_at=now - timedelta(days=1) if closed else None,
        )
        db_session.add(row)
        rows[name] = row
    db_session.flush()
    params = {"location": location, "sort": sort, "limit": 20, "kind": "roles"}
    global_response = client.get("/feed", params=params)
    preferred_response = client.get("/feed", params={**params, "prefer_country": "in"})
    assert global_response.status_code == preferred_response.status_code == 200
    global_body, preferred_body = global_response.json(), preferred_response.json()
    assert global_body["total"] == preferred_body["total"] == 5
    assert global_body["open_total"] == preferred_body["open_total"] == 5
    global_slugs = [item["slug"] for item in global_body["items"]]
    preferred_slugs = [item["slug"] for item in preferred_body["items"]]
    assert set(global_slugs) == set(preferred_slugs)
    assert rows["closed-local"].slug not in preferred_slugs
    if sort == "deadline":
        assert preferred_slugs == global_slugs
    else:
        assert preferred_slugs != global_slugs
        assert preferred_slugs == [
            rows[name].slug
            for name in [
                "local",
                "global-null",
                "global-blank",
                "foreign-remote",
                "foreign-office",
            ]
        ]


@pytest.mark.parametrize("country", ["IND", "I", "1N", "", "India"])
def test_prefer_country_rejects_invalid_values(client: TestClient, country: str) -> None:
    assert client.get("/feed", params={"prefer_country": country}).status_code == 422


@pytest.fixture
def role_listings(db_session):
    suffix = uuid.uuid4().hex
    location = f"RoleSignals-{suffix}"
    now = datetime.now(UTC)
    definitions = {
        "missing": ({}, None, 2),
        "unpaid": ({"compensation": {"unpaid": True, "source": "unstop"}}, None, 2),
        "paid": ({"compensation": {"paid": True, "source": "text"}}, None, 2),
        "monthly": (
            {
                "compensation": {"min": 5000, "max": 15000, "currency": "INR", "period": "month"},
                "part_time": True,
                "duration_months": 3,
                "job_offer": True,
            },
            None,
            2,
        ),
        "yearly": (
            {
                "compensation": {"min": 120000, "max": 240000, "currency": "INR", "period": "year"},
                "timing": "part_time",
                "duration_months": 6,
                "offers_ppo": True,
            },
            None,
            5,
        ),
        "foreign": (
            {
                "compensation": {"min": 10000, "max": 20000, "currency": "USD", "period": "month"},
                "duration_months": 12,
            },
            None,
            20,
        ),
        "hourly": ({"compensation": {"max": 500, "currency": "INR", "period": "hour"}}, None, 2),
        "malformed": (
            {
                "compensation": {"max": "unknown", "currency": "INR", "period": "month"},
                "duration_months": "unknown",
            },
            None,
            2,
        ),
        "old-posted": ({}, now - timedelta(days=40), 0),
        "fresh-posted": ({}, now - timedelta(hours=12), 40),
    }
    rows = {}
    for name, (meta, posted_at, first_seen_days) in definitions.items():
        row = models.Opportunity(
            slug=f"role-signals-{name}-{suffix}",
            title="Software Developer Intern",
            title_normalized="software developer intern",
            category="internship",
            location=location,
            country="IN",
            meta=meta,
            posted_at=posted_at,
            apply_url=f"https://example.com/role-signals/{name}/{suffix}",
            status="active",
            first_seen_at=now - timedelta(days=first_seen_days),
            last_seen_at=now,
        )
        db_session.add(row)
        rows[name] = row
    db_session.flush()
    return location, rows


@pytest.mark.parametrize(
    "params,expected",
    [
        ({"paid": "true"}, {"paid", "monthly", "yearly", "foreign", "hourly", "malformed"}),
        ({"paid": "false"}, {"missing", "unpaid", "old-posted", "fresh-posted"}),
        ({"min_stipend": 15000}, {"monthly", "yearly"}),
        ({"min_stipend": 20000}, {"yearly"}),
        ({"min_stipend": 0}, {"monthly", "yearly"}),
        ({"part_time": "true"}, {"monthly", "yearly"}),
        ({"max_duration": 3}, {"monthly"}),
        ({"max_duration": 6}, {"monthly", "yearly"}),
        ({"job_offer": "true"}, {"monthly", "yearly"}),
        ({"posted_within": 1}, {"fresh-posted"}),
        (
            {"posted_within": 3},
            {"missing", "unpaid", "paid", "monthly", "hourly", "malformed", "fresh-posted"},
        ),
        (
            {"posted_within": 7},
            {
                "missing",
                "unpaid",
                "paid",
                "monthly",
                "yearly",
                "hourly",
                "malformed",
                "fresh-posted",
            },
        ),
        (
            {"posted_within": 30},
            {
                "missing",
                "unpaid",
                "paid",
                "monthly",
                "yearly",
                "foreign",
                "hourly",
                "malformed",
                "fresh-posted",
            },
        ),
        ({"paid": "true", "part_time": "true", "max_duration": 3}, {"monthly"}),
    ],
)
def test_feed_role_signal_filters(client, role_listings, params, expected):
    location, rows = role_listings
    response = client.get("/feed", params={"location": location, "limit": 100, **params})
    assert response.status_code == 200
    assert {item["slug"] for item in response.json()["items"]} == {
        rows[name].slug for name in expected
    }


def test_absent_pay_filter_includes_unknown_pay_and_false_only_flags_do_not_filter(
    client, role_listings
):
    location, rows = role_listings
    for params in ({}, {"part_time": "false", "job_offer": "false"}):
        response = client.get("/feed", params={"location": location, "limit": 100, **params})
        assert response.status_code == 200
        assert {item["slug"] for item in response.json()["items"]} == {
            row.slug for row in rows.values()
        }


@pytest.mark.parametrize(
    "role,title",
    [
        ("software", "Software Developer"),
        ("data", "Data Scientist"),
        ("design", "UX Designer"),
        ("marketing", "Marketing Intern"),
        ("finance", "Finance Intern"),
        ("hr", "Recruiter"),
        ("sales", "Sales Intern"),
        ("product", "Product Intern"),
        ("operations", "Operations Intern"),
        ("content", "Content Writer"),
        ("engineering", "Mechanical Engineering Intern"),
        ("research", "Research Intern"),
    ],
)
def test_feed_role_matches_title(client, db_session, role, title):
    suffix = uuid.uuid4().hex
    now = datetime.now(UTC)
    rows = []
    for index, value in enumerate((title, "Unrelated opportunity")):
        row = models.Opportunity(
            slug=f"role-fts-{index}-{suffix}",
            title=value,
            title_normalized=value.lower(),
            category="internship",
            location=suffix,
            apply_url=f"https://example.com/{suffix}/{index}",
            status="active",
            first_seen_at=now,
            last_seen_at=now,
        )
        db_session.add(row)
        rows.append(row)
    db_session.flush()
    response = client.get("/feed", params={"location": suffix, "role": role})
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()["items"]] == [rows[0].slug]


@pytest.mark.parametrize(
    "params",
    [
        {"posted_within": 2},
        {"posted_within": 0},
        {"posted_within": 31},
        {"role": "unknown"},
        {"role": "software | sales"},
        {"min_stipend": -1},
        {"max_duration": 0},
        {"max_duration": 25},
    ],
)
def test_feed_rejects_invalid_role_filters(client, params):
    assert client.get("/feed", params=params).status_code == 422


@pytest.mark.parametrize("path", ["/feed", "/search"])
@pytest.mark.parametrize("role", ["engineering", "research"])
def test_read_routes_accept_new_domains_and_reject_unknown_roles(client, path, role):
    params = {"role": role, "location": uuid.uuid4().hex}
    if path == "/search":
        params["q"] = "research"
    assert client.get(path, params=params).status_code == 200
    assert client.get(path, params={**params, "role": "unknown"}).status_code == 422


@pytest.mark.parametrize("role", ROLE_TERMS)
def test_every_role_term_matches_its_title_and_trigger_vector(db_session, role):
    suffix = uuid.uuid4().hex
    rows = [
        models.Opportunity(
            slug=f"role-term-{suffix}-{index}",
            title=term.strip().replace(" <-> ", " "),
            apply_url="https://example.com/apply",
        )
        for index, term in enumerate(ROLE_TERMS[role].split("|"))
    ]
    db_session.add_all(rows)
    db_session.flush()

    opportunity = models.Opportunity
    english_match = opportunity.search_tsv.bool_op("@@")(
        func.to_tsquery("english", ROLE_TERMS[role])
    )
    query = select(opportunity.title, role_match_expression(role), english_match).where(
        opportunity.id.in_([row.id for row in rows])
    )
    matches = db_session.execute(query).all()
    assert len(matches) == len(rows)
    for title, title_matches, vector_matches in matches:
        assert title_matches is True, title
        assert vector_matches is True, title


@pytest.mark.parametrize(
    "title,company_name",
    [
        ("Business Development Associate", None),
        ("Campus Ambassador", "Software Ltd"),
    ],
)
def test_software_role_rejects_english_vector_only_matches(db_session, title, company_name):
    slug = f"role-vector-only-{uuid.uuid4().hex}"
    company = models.Company(slug=slug, name=company_name) if company_name else None
    opportunity = models.Opportunity(
        slug=slug, title=title, company=company, apply_url="https://example.com/apply"
    )
    db_session.add(opportunity)
    db_session.flush()

    english_match = models.Opportunity.search_tsv.bool_op("@@")(
        func.to_tsquery("english", ROLE_TERMS["software"])
    )
    query = select(role_match_expression("software"), english_match).where(
        models.Opportunity.id == opportunity.id
    )
    assert db_session.execute(query).one() == (False, True)


def test_early_experience_matches_legacy_filter_across_titles_and_ranks(db_session):
    suffix = uuid.uuid4().hex
    titles = (
        "Senior Engineer",
        "Senior Engineer - New Grad",
        "Engineering Manager",
        "Coordinator",
        None,
    )
    opportunity = models.Opportunity
    ids = []
    for rank in (0, 1, 2, None):
        rows = [
            opportunity(
                slug=f"early-{suffix}-{rank}-{index}",
                title=title or "Coordinator",
                title_normalized=title.lower() if title is not None else None,
                category="job",
                apply_url="https://example.com/apply",
            )
            for index, title in enumerate(titles)
        ]
        db_session.add_all(rows)
        db_session.flush()
        rank_ids = [row.id for row in rows]
        db_session.execute(
            update(opportunity).where(opportunity.id.in_(rank_ids)).values(role_rank=rank)
        )
        ids.extend(rank_ids)

    title = func.coalesce(opportunity.title_normalized, "")
    legacy_title_filter = or_(
        not_(title.op("~*")(SENIOR_TITLE_PATTERN)),
        *[title.op("~*")(pattern) for pattern in EARLY_CAREER_TITLE_PATTERNS],
    )
    candidates = select(opportunity.id).where(opportunity.id.in_(ids))
    legacy_ids = set(
        db_session.scalars(candidates.where(legacy_title_filter, student_rank_expression() < 2))
    )
    assert set(db_session.scalars(candidates.where(*experience_filters("early")))) == legacy_ids


@pytest.mark.parametrize(
    "role,title,matches",
    [
        ("software", "Security Engineer, New Grad", True),
        ("software", "Site Reliability Engineer", True),
        ("software", "Database Engineer Intern", True),
        ("software", "Kernel Engineer - New Grad", True),
        ("software", "Forward Deployed Infrastructure Engineer", True),
        ("software", "Intern Network Engineer", True),
        ("software", "Solutions Engineer intern", True),
        ("software", "Technical Support Engineer", True),
        ("software", "Member of Technical Staff", True),
        ("software", "IT Support Trainee", True),
        ("software", "React Native Internship", True),
        ("software", "SWE Intern", True),
        ("software", "SDET Intern", True),
        ("software", "QA Intern", True),
        ("software", "SRE Intern", True),
        ("software", "Full Stack Intern", True),
        ("software", "Front End Intern", True),
        ("software", "Back End Intern", True),
        ("software", "Cybersecurity Intern", True),
        ("software", "Information Security Intern", True),
        ("software", "Systems Engineer Intern", True),
        ("software", "IT Administrator", True),
        ("software", "Systems Administrator", True),
        ("engineering", "Graduate Engineer Trainee", True),
        ("engineering", "Engineering Intern (Summer 2027)", True),
        ("engineering", "Engineering Internship", True),
        ("engineering", "Intern - Process Engineer", True),
        ("engineering", "Supplier Quality Engineer", True),
        ("engineering", "Project Engineer Intern", True),
        ("software", "Mechanical Engineer", False),
        ("software", "Security Guard", False),
        ("software", "Network Marketing Associate", False),
        ("software", "Customer Support Representative", False),
        ("software", "Support Intern", False),
        ("software", "Administrator Intern", False),
        ("software", "Graduate Engineer Trainee", False),
        ("software", "Engineering Intern (Summer 2027)", False),
    ],
)
def test_domain_matching_real_titles(db_session, role, title, matches):
    suffix = uuid.uuid4().hex
    # A software company name must never qualify a non-software title by itself.
    company = models.Company(slug=f"domain-real-{suffix}", name="Software Developers")
    opportunity = models.Opportunity(
        slug=f"domain-real-{suffix}",
        company=company,
        title=title,
        apply_url="https://example.com/apply",
    )
    db_session.add(opportunity)
    db_session.flush()
    matched_id = db_session.scalar(
        select(models.Opportunity.id).where(
            models.Opportunity.id == opportunity.id, role_match_expression(role)
        )
    )
    assert (matched_id == opportunity.id) is matches


def test_search_applies_shared_role_filters(client, role_listings):
    location, rows = role_listings
    response = client.get(
        "/search",
        params={"q": "software", "location": location, "part_time": "true", "max_duration": 3},
    )
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()["items"]] == [rows["monthly"].slug]


@pytest.mark.parametrize("also_paid", [False, True])
def test_paid_filter_excludes_explicit_text_unpaid(client, db_session, also_paid):
    suffix = uuid.uuid4().hex
    now = datetime.now(UTC)
    compensation = {"unpaid": True, "source": "text"}
    if also_paid:
        compensation["paid"] = True
    row = models.Opportunity(
        slug=f"text-unpaid-{suffix}",
        title="Software Intern",
        category="internship",
        location=suffix,
        country="IN",
        meta={"compensation": compensation},
        apply_url=f"https://example.com/text-unpaid/{suffix}",
        status="active",
        first_seen_at=now,
        last_seen_at=now,
    )
    db_session.add(row)
    db_session.flush()
    unfiltered = client.get("/feed", params={"location": suffix})
    paid_only = client.get("/feed", params={"location": suffix, "paid": "true"})
    assert unfiltered.status_code == paid_only.status_code == 200
    assert [item["slug"] for item in unfiltered.json()["items"]] == [row.slug]
    assert paid_only.json()["items"] == []
    assert paid_only.json()["total"] == 0
