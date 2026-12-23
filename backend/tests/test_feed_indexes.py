"""Check the migrated indexes against the same bound expressions the API uses."""

from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.expression import ClauseElement, Executable

from core.models import Opportunity
from core.opportunity_filters import open_opportunity_filters, role_match_expression


class _Explain(Executable, ClauseElement):
    inherit_cache = False

    def __init__(self, query):
        self.query = query


@compiles(_Explain, "postgresql")
def _compile_explain(element, compiler, **kwargs):
    return "EXPLAIN " + compiler.process(element.query, **kwargs)


@pytest.fixture
def plan_connection(engine):
    with engine.connect() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        connection.execute(text("SET LOCAL enable_bitmapscan = on"))
        yield connection


def test_open_opportunity_filters_use_student_visible_index(plan_connection):
    # On a small table these cost about the same, so leave one candidate. Rolled back on exit.
    plan_connection.execute(text("SET LOCAL lock_timeout = '10s'"))
    # A bitmap scan would also print the index predicate, as its recheck condition.
    plan_connection.execute(text("SET LOCAL enable_bitmapscan = off"))
    for name in ("ix_opportunities_active_deadline", "ix_opportunities_company_active"):
        plan_connection.execute(text(f"DROP INDEX {name}"))
    query = select(Opportunity.id).where(*open_opportunity_filters(), Opportunity.category == "job")
    plan = "\n".join(plan_connection.scalars(_Explain(query)))

    assert "ix_opportunities_student_visible" in plan, plan
    assert "eligible_experienced_only" not in plan, plan
    assert "School Students" not in plan, plan


def test_software_role_uses_title_simple_index(plan_connection):
    # Give the small test corpus body-only matches so the two GIN indexes
    # have different costs. The connection rolls these rows back on exit.
    slug_prefix = f"test-feed-index-{uuid4().hex}"
    description = "software " + " ".join(f"lexeme{number}" for number in range(256))
    plan_connection.execute(
        insert(Opportunity.__table__),
        [
            {
                "slug": f"{slug_prefix}-{number}",
                "title": "Campus Ambassador",
                "description_raw": description,
                "apply_url": "https://example.com/apply",
            }
            for number in range(64)
        ],
    )
    query = select(Opportunity.id).where(role_match_expression("software"))
    plan = "\n".join(plan_connection.scalars(_Explain(query)))

    assert "ix_opportunities_title_simple" in plan, plan


def test_feed_indexes_are_valid(engine):
    with engine.connect() as connection:
        indexes = dict(
            connection.execute(
                text("""
                    SELECT c.relname, i.indisvalid
                    FROM pg_index AS i
                    JOIN pg_class AS c ON c.oid = i.indexrelid
                    WHERE i.indrelid = 'opportunities'::regclass
                      AND c.relname IN (:visibility_index, :title_index)
                """),
                {
                    "visibility_index": "ix_opportunities_student_visible",
                    "title_index": "ix_opportunities_title_simple",
                },
            )
            .tuples()
            .all()
        )

    assert indexes == {
        "ix_opportunities_student_visible": True,
        "ix_opportunities_title_simple": True,
    }
