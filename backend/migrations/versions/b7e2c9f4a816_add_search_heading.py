"""Store the title and company words of each listing, and index what search can show.

Every step can run again, so a failed run is repaired by running the upgrade once more.
"""

import time

from alembic import op
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

revision = "b7e2c9f4a816"
down_revision = "ca67bd3e2041"
branch_labels = None
depends_on = None

LOCK_NOT_AVAILABLE = "55P03"
ATTEMPTS = 20
BATCH = 2000

# Frozen SQL from the default eligibility filters at this revision.
_SEARCHABLE = """
status = 'active'
AND CAST((meta ->> 'eligible_experienced_only') AS BOOLEAN) IS NOT true
AND CASE WHEN (jsonb_typeof(meta['eligibility']) = 'array')
    THEN jsonb_array_length(meta['eligibility']) = 1
        AND (meta['eligibility'] @> '["School Students"]'::jsonb)
    ELSE false END IS NOT true
"""


def _set_search_trigger(*, heading: bool) -> None:
    op.get_bind().exec_driver_sql(f"""
        CREATE OR REPLACE FUNCTION opportunities_search_tsv_trigger() RETURNS trigger
        LANGUAGE plpgsql AS $trigger$
        DECLARE
            company_name_text text;
        BEGIN
            -- Skip the (expensive) FTS recompute when an UPDATE changes no
            -- text-relevant column - is_hidden/last_seen_at/status/deadline bumps
            -- keep the existing vector. INSERT always computes (no OLD row).
            IF TG_OP = 'UPDATE'
               AND NEW.title IS NOT DISTINCT FROM OLD.title
               AND NEW.summary IS NOT DISTINCT FROM OLD.summary
               AND NEW.description_raw IS NOT DISTINCT FROM OLD.description_raw
               AND NEW.company_id IS NOT DISTINCT FROM OLD.company_id
            THEN
                RETURN NEW;
            END IF;

            SELECT name INTO company_name_text FROM companies WHERE id = NEW.company_id;

            NEW.search_tsv :=
                setweight(to_tsvector('english', coalesce(NEW.title, '')), 'A') ||
                setweight(to_tsvector('english', coalesce(company_name_text, '')), 'A') ||
                setweight(to_tsvector('english', coalesce(NEW.summary, '')), 'B') ||
                setweight(to_tsvector('english', coalesce(NEW.description_raw, '')), 'C');
            {"NEW.heading_tsv := ts_filter(NEW.search_tsv, '{A}');" if heading else ""}

            RETURN NEW;
        END;
        $trigger$
    """)


def _with_lock_retry(connection: Connection, statement: str) -> None:
    """A crawl can hold the table for a while. Waiting in line would also block readers."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            connection.exec_driver_sql(statement)
            return
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) != LOCK_NOT_AVAILABLE or attempt == ATTEMPTS:
                raise
            print(f"opportunities is busy, attempt {attempt} of {ATTEMPTS}", flush=True)
            time.sleep(1)


def _fill_heading(connection: Connection) -> None:
    first, last = connection.execute(text("SELECT min(id), max(id) FROM opportunities")).one()
    if first is None:
        return
    filled = 0
    for start in range(first, last + 1, BATCH):
        filled += connection.execute(
            text("""
                UPDATE opportunities SET heading_tsv = ts_filter(search_tsv, '{A}')
                WHERE id >= :start AND id < :stop
                  AND heading_tsv IS NULL AND search_tsv IS NOT NULL
            """),
            {"start": start, "stop": start + BATCH},
        ).rowcount
    print(f"search headings filled: {filled}", flush=True)


def _replace_index(connection: Connection, name: str, definition: str, *, drop: str) -> None:
    invalid = connection.execute(
        text("""
            SELECT 1 FROM pg_index AS i JOIN pg_class AS c ON c.oid = i.indexrelid
            WHERE i.indrelid = 'opportunities'::regclass AND c.relname = :name AND NOT i.indisvalid
        """),
        {"name": name},
    ).scalar_one_or_none()
    if invalid:
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    connection.exec_driver_sql(
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON opportunities {definition}"
    )
    connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {drop}")


def upgrade() -> None:
    with op.get_context().autocommit_block():
        connection = op.get_bind()
        previous = {
            name: connection.exec_driver_sql(f"SHOW {name}").scalar_one()
            for name in ("statement_timeout", "lock_timeout")
        }
        try:
            connection.exec_driver_sql("SET lock_timeout = '3s'")
            _with_lock_retry(
                connection,
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS heading_tsv tsvector",
            )
            # The trigger comes first, so a listing written during the fill is complete.
            _set_search_trigger(heading=True)
            # Batches and concurrent builds can wait for a crawl beyond the usual limits.
            connection.exec_driver_sql("SET lock_timeout = 0")
            connection.exec_driver_sql("SET statement_timeout = '10min'")
            _fill_heading(connection)
            _replace_index(
                connection,
                "ix_opportunities_searchable",
                f"(category, id) WHERE {_SEARCHABLE}",
                drop="ix_opportunities_student_visible",
            )
        finally:
            for name, value in previous.items():
                connection.execute(
                    text("SELECT set_config(:name, :value, false)"), {"name": name, "value": value}
                )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        connection = op.get_bind()
        _set_search_trigger(heading=False)
        _replace_index(
            connection,
            "ix_opportunities_student_visible",
            f"(category, id) WHERE listing_conflict IS false AND {_SEARCHABLE}",
            drop="ix_opportunities_searchable",
        )
        _with_lock_retry(connection, "ALTER TABLE opportunities DROP COLUMN IF EXISTS heading_tsv")
