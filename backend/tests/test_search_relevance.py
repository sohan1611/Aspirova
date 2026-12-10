"""Search relevance against a labelled corpus in the test database."""

from uuid import uuid4

import pytest

from api import search_suggestions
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
