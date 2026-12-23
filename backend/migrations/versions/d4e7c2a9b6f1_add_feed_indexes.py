"""Index student-visible opportunities and exact-word title search."""

from alembic import op
from sqlalchemy import text
from sqlalchemy.engine import Connection

revision = "d4e7c2a9b6f1"
down_revision = "ab42e56c1d73"
branch_labels = None
depends_on = None

# Frozen SQL from the default eligibility filters at this revision.
_STUDENT_VISIBLE = """
status = 'active' AND listing_conflict IS false
AND CAST((meta ->> 'eligible_experienced_only') AS BOOLEAN) IS NOT true
AND CASE WHEN (jsonb_typeof(meta['eligibility']) = 'array')
    THEN jsonb_array_length(meta['eligibility']) = 1
        AND (meta['eligibility'] @> '["School Students"]'::jsonb)
    ELSE false END IS NOT true
"""

_INDEXES = (
    ("ix_opportunities_student_visible", f"(category, id) WHERE {_STUDENT_VISIBLE}"),
    ("ix_opportunities_title_simple", "USING gin (to_tsvector('simple', title))"),
)


def _drop_invalid_index(connection: Connection, name: str) -> None:
    # regclass supplies a quoted, schema-qualified identifier when required.
    invalid_index = connection.execute(
        text("""
            SELECT i.indexrelid::regclass::text
            FROM pg_index AS i
            JOIN pg_class AS c ON c.oid = i.indexrelid
            WHERE i.indrelid = 'opportunities'::regclass
              AND c.relname = :name AND NOT i.indisvalid
        """),
        {"name": name},
    ).scalar_one_or_none()
    if invalid_index is not None:
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {invalid_index}")


def upgrade() -> None:
    with op.get_context().autocommit_block():
        connection = op.get_bind()
        previous_timeout = connection.exec_driver_sql("SHOW statement_timeout").scalar_one()
        # Concurrent builds can wait for readers beyond the normal query timeout.
        connection.exec_driver_sql("SET statement_timeout = '10min'")
        try:
            for name, definition in _INDEXES:
                _drop_invalid_index(connection, name)
                connection.exec_driver_sql(
                    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON opportunities {definition}"
                )
        finally:
            connection.execute(
                text("SELECT set_config('statement_timeout', :timeout, false)"),
                {"timeout": previous_timeout},
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in reversed(_INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
