"""Search relevance against a labelled corpus in the test database."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from api import search_suggestions
from api.search import _search_ordering, search_base_filters, search_predicate
from core import models
from tests.test_search import client as client, db_session as db_session


@pytest.fixture
def corpus(db_session, monkeypatch):
    monkeypatch.setattr(search_suggestions, "_company_terms", {})
    monkeypatch.setattr(search_suggestions, "_company_terms_expires", 0.0)
    suffix = uuid4().hex
    location = f"Search Relevance {suffix}"
    google = models.Company(slug=f"google-{suffix}", name="Google Inc", name_normalized="google")
    goggle = models.Company(slug=f"goggle-{suffix}", name="Goggle")
    rows = {}

    def add(label, title, category, *, summary=None, rank=0, company=google):
        row = models.Opportunity(
            slug=f"{label}-{suffix}",
            title=title,
            category=category,
            summary=summary,
            company=company,
            location=location,
            role_rank=rank,
            status="active",
            apply_url=f"https://example.test/{suffix}/{label}",
        )
        rows[label] = row.slug
        db_session.add(row)

    for intent, category, title, other_category in (
        ("hackathon", "hackathon", "Campus Code Jam", "internship"),
        ("scholarship", "scholarship", "Graduate Access Award", "internship"),
        ("internship", "internship", "Summer Placement", "job"),
    ):
        add(f"{intent}-intent", title, category, summary=intent, rank=2)
        add(f"{intent}-title", f"University {intent.title()} Coordinator", other_category, rank=1)
        add(f"{intent}-summary", "Campus Outreach Assistant", other_category, summary=intent)

    add("role-title", "Software Engineer", "job", rank=2)
    add(
        "role-summary",
        "Software Assistant",
        "job",
        summary="Engineer and Google alumni",
        company=goggle,
    )
    db_session.flush()
    return location, rows


@pytest.mark.parametrize("query", ["hackathon", "scholarship", "internship"])
def test_category_intent_ranks_category_then_title_then_summary(client, corpus, query):
    location, rows = corpus
    response = client.get("/search", params={"q": query, "location": location})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert [item["slug"] for item in body["items"]] == [
        rows[f"{query}-intent"],
        rows[f"{query}-title"],
        rows[f"{query}-summary"],
    ]
    assert "suggestion" not in body


@pytest.mark.parametrize("sort", ["recent", "deadline", "prize", "pay", "student"])
def test_non_student_ordering_does_not_use_intent_tiers(client, corpus, sort):
    location, rows = corpus
    response = client.get(
        "/search",
        params={"q": "hackathon", "location": location, "sort": sort, "students": "false"},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["slug"] == rows["hackathon-title"]


@pytest.mark.parametrize(
    ("query", "leading_slug", "last_slug"),
    [("google", None, "role-summary"), ("software engineer", "role-title", "role-summary")],
)
def test_company_and_role_queries_keep_title_company_tier(
    client, corpus, query, leading_slug, last_slug
):
    location, rows = corpus
    response = client.get("/search", params={"q": query, "location": location})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] > 1
    assert body["items"][-1]["slug"] == rows[last_slug]
    if leading_slug:
        assert body["items"][0]["slug"] == rows[leading_slug]
    else:
        assert body["items"][0]["company"]["name"] == "Google Inc"
    assert "suggestion" not in body


@pytest.mark.parametrize(
    ("query", "suggestion"),
    [("gogle", "google"), ("software engnieer", "software engineer"), ("googleinc", "google inc")],
)
def test_zero_results_suggest_a_matching_query(client, corpus, query, suggestion):
    location, _ = corpus
    response = client.get("/search", params={"q": query, "location": location})

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "query": query, "suggestion": suggestion}
    rerun = client.get("/search", params={"q": suggestion, "location": location})
    assert rerun.status_code == 200
    assert rerun.json()["total"] > 0
    assert "suggestion" not in rerun.json()


@pytest.mark.parametrize(
    ("query", "category"),
    [("qzxvprgk", None), ("gog", None), ("gogle", "competition"), ("desginer", None)],
)
def test_no_suggestion_for_nonsense_short_terms_or_corrections_with_no_results(
    client, corpus, query, category
):
    location, _ = corpus
    params = {"q": query, "location": location}
    if category:
        params["category"] = category
    response = client.get("/search", params=params)

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "query": query}


@pytest.fixture
def tied_matches(db_session):
    """Sixty matches that share few dates, pays and ranks, so most of them tie."""
    suffix = uuid4().hex
    location = f"Search Paging {suffix}"
    company = models.Company(slug=f"paging-{suffix}", name="Paging Labs")
    now = datetime.now(UTC)
    for number in range(60):
        pay = {"min": 1000 * (number % 4), "currency": "INR", "period": "month"}
        db_session.add(
            models.Opportunity(
                slug=f"paging-{number}-{suffix}",
                title="Botany Assistant" if number % 5 == 0 else "Campus Assistant",
                description_raw="botany " * (1 + number % 3),
                category="internship" if number % 2 else "job",
                company=company,
                location=location,
                posted_at=now - timedelta(days=number % 3),
                deadline=now + timedelta(days=5 + number % 4) if number % 7 else None,
                meta={"compensation": pay} if number % 3 else None,
                status="active",
                apply_url=f"https://example.test/{suffix}/{number}",
            )
        )
    db_session.flush()
    return location


@pytest.mark.parametrize("students", [True, False])
@pytest.mark.parametrize("sort", ["student", "recent", "deadline", "pay", "prize"])
@pytest.mark.parametrize("query", ["botany", "botany internship or botany"])
def test_pages_follow_the_full_ordering(client, db_session, tied_matches, query, sort, students):
    filters = search_base_filters(location=[tied_matches])
    predicate, relevance, total = search_predicate(db_session, query, filters)
    assert total == 60
    expected = db_session.scalars(
        select(models.Opportunity.slug)
        .where(*filters, predicate)
        .order_by(*_search_ordering(sort, relevance, students, q=query))
    ).all()

    params = {"q": query, "location": tied_matches, "sort": sort, "students": students}
    pages = [
        client.get("/search", params={**params, "page": page, "limit": 17}).json()["items"]
        for page in range(1, 6)
    ]
    assert [len(page) for page in pages] == [17, 17, 17, 9, 0]
    assert [item["slug"] for page in pages for item in page] == expected


def test_heading_words_follow_the_title(db_session, tied_matches):
    row = db_session.scalars(
        select(models.Opportunity).where(models.Opportunity.location == tied_matches).limit(1)
    ).one()

    def matches(word: str) -> bool:
        heading = models.Opportunity.heading_tsv.op("@@")(func.plainto_tsquery("english", word))
        return db_session.scalar(select(heading).where(models.Opportunity.id == row.id))

    assert matches("paging assistant")
    row.title = "Marine Researcher"
    db_session.flush()
    assert matches("marine researchers paging")
    assert not matches("assistant")
    # The description is searchable, but it is not part of the heading.
    assert not matches("botany")
