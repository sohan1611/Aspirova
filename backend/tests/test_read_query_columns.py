from typing import Any

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from api.company import router as company_router
from api.feed import get_feed, router
from api.middleware import _declared_query_param_names
from api.opportunity_loading import load_opportunity_page
from api.trending import router as trending_router
from core import models
from core.cache import build_cache_key


class _CaptureResult:
    def unique(self):
        return self

    def all(self) -> list:
        return []


class _CaptureSession:
    statement: Any | None = None

    def execute(self, statement):
        self.statement = statement
        return _CaptureResult()

    scalars = execute


def _compiled_sql(statement) -> str:
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": False},
        )
    ).lower()


@pytest.mark.parametrize("sort", ["student", "deadline", "prize"])
@pytest.mark.parametrize("prefer_logos", [False, True])
def test_feed_list_query_does_not_select_heavy_opportunity_columns(
    sort: str, prefer_logos: bool
) -> None:
    db = _CaptureSession()

    response = get_feed(
        category=None,
        kind=None,
        remote=None,
        company=None,
        location=None,
        scope=None,
        country=None,
        remote_abroad=False,
        prefer_country=None,
        prefer_logos=prefer_logos,
        source=None,
        experience=None,
        grad_year=None,
        stage=None,
        degree=None,
        campus=None,
        work_authorization=None,
        eligibility_stated=False,
        visa=None,
        # Called as a plain function, not through FastAPI, so an omitted
        # parameter keeps its Query(...) default OBJECT rather than resolving to
        # None. Every new /feed parameter must be listed here or the helpers
        # receive a Query and fail with an unrelated-looking TypeError.
        comp_type=None,
        registration=None,
        deadline_within=None,
        organiser_type=None,
        mode=None,
        prize_min=None,
        status=None,
        paid=None,
        min_stipend=None,
        part_time=None,
        max_duration=None,
        job_offer=None,
        posted_within=None,
        role=None,
        top=None,
        sort=sort,
        page=1,
        limit=20,
        db=db,
    )

    assert response.model_dump() == {
        "items": [],
        "total": 0,
        "open_total": 0,
        "page": 1,
        "limit": 20,
    }
    assert db.statement is not None
    compiled = _compiled_sql(db.statement)
    assert "description_raw" not in compiled
    assert "search_tsv" not in compiled
    assert "opportunities.embedding" not in compiled
    # This query sorts every match, so it carries ids only; the page loader reads the cards.
    assert "opportunities.slug" not in compiled
    assert ("source_rank" in compiled) is (sort == "student")


def test_page_loader_selects_card_columns_without_heavy_ones() -> None:
    db = _CaptureSession()

    assert load_opportunity_page(db, [1, 2]) == []

    compiled = _compiled_sql(db.statement)
    for heavy in ("description_raw", "search_tsv", "opportunities.embedding"):
        assert heavy not in compiled
    for column in ("slug", "title", "location", "destination_facts"):
        assert f"opportunities.{column}" in compiled


def test_full_opportunity_entity_select_defers_search_tsv_only() -> None:
    compiled = str(select(models.Opportunity)).lower()

    assert "search_tsv" not in compiled
    assert "description_raw" in compiled
    assert "opportunities.embedding" in compiled


def test_preferred_country_is_part_of_feed_response_cache_key() -> None:
    route = next(
        route for route in router.routes if isinstance(route, APIRoute) and route.path == "/feed"
    )
    declared = _declared_query_param_names(route)
    assert declared is not None and "prefer_country" in declared
    global_key = build_cache_key("/feed", [], declared)
    india_key = build_cache_key("/feed", [("prefer_country", "IN")], declared)
    us_key = build_cache_key("/feed", [("prefer_country", "US")], declared)
    assert len({global_key, india_key, us_key}) == 3


def test_role_filters_are_part_of_feed_response_cache_key() -> None:
    route = next(
        route for route in router.routes if isinstance(route, APIRoute) and route.path == "/feed"
    )
    declared = _declared_query_param_names(route)
    assert declared is not None
    base = build_cache_key("/feed", [], declared)
    for key, value in {
        "paid": "true",
        "min_stipend": "10000",
        "part_time": "true",
        "max_duration": "6",
        "job_offer": "true",
        "posted_within": "7",
        "role": "software",
    }.items():
        assert key in declared
        assert build_cache_key("/feed", [(key, value)], declared) != base


@pytest.mark.parametrize(
    "endpoint_router,path",
    [
        (router, "/feed"),
        (company_router, "/companies/top"),
        (trending_router, "/trending"),
    ],
)
def test_logo_preference_is_part_of_response_cache_key(endpoint_router, path) -> None:
    route = next(
        route
        for route in endpoint_router.routes
        if isinstance(route, APIRoute) and route.path == path
    )
    declared = _declared_query_param_names(route)
    assert declared is not None and "prefer_logos" in declared
    assert build_cache_key(path, [], declared) != build_cache_key(
        path, [("prefer_logos", "true")], declared
    )
