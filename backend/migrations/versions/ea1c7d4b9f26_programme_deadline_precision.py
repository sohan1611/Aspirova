"""Nullable programme deadline evidence, with no table scan or data rewrite.

Revision ID: ea1c7d4b9f26
Revises: e7b2c4d9a513
"""

from alembic import op

revision = "ea1c7d4b9f26"
down_revision = "e7b2c4d9a513"
branch_labels = None
depends_on = None

LOCK_TIMEOUT = "3s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    # Existing rows start with NULL and use the legacy derivation until refresh
    # can attach evidence. NOT VALID still checks every new insert and update.
    op.execute("""
        ALTER TABLE programme_editions
            ADD COLUMN closes_precision text,
            ADD COLUMN closes_timezone text,
            ADD COLUMN closes_source_text text,
            ADD CONSTRAINT ck_programme_editions_closes_precision
                CHECK (closes_precision IN ('minute', 'day', 'month', 'unknown')) NOT VALID
        """)


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("""
        ALTER TABLE programme_editions
            DROP CONSTRAINT ck_programme_editions_closes_precision,
            DROP COLUMN closes_precision,
            DROP COLUMN closes_timezone,
            DROP COLUMN closes_source_text
        """)
