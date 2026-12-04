"""Add nullable posting-date provenance without rewriting or scanning the table.

Revision ID: e7b2c4d9a513
Revises: c1d8e5a9b472
"""

import time
from collections.abc import Callable

from alembic import op
from sqlalchemy.exc import OperationalError

revision = "e7b2c4d9a513"
down_revision = "c1d8e5a9b472"
branch_labels = None
depends_on = None

LOCK_TIMEOUT = "3s"
ATTEMPTS = 5
PAUSE_SECONDS = 1.0
LOCK_NOT_AVAILABLE = "55P03"


def _with_lock_retry(change: Callable[[], None]) -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with bind.begin_nested():
                change()
            return
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) != LOCK_NOT_AVAILABLE:
                raise
            print(f"posting-date migration lock busy: attempt={attempt}/{ATTEMPTS}", flush=True)
            time.sleep(PAUSE_SECONDS)
    raise RuntimeError(
        "Posting-date migration lock busy after bounded retries; run again when idle"
    )


def upgrade() -> None:
    # Existing values are NULL. NOT VALID skips a redundant scan under the
    # ALTER lock and still enforces the constraint on all writes.
    _with_lock_retry(
        lambda: op.get_bind().exec_driver_sql(
            "ALTER TABLE opportunities ADD COLUMN posted_at_kind text, "
            "ADD CONSTRAINT ck_opportunities_posted_at_kind "
            "CHECK (posted_at_kind IN ('published', 'updated', 'first_seen', 'unknown')) NOT VALID"
        )
    )


def downgrade() -> None:
    _with_lock_retry(
        lambda: op.get_bind().exec_driver_sql(
            "ALTER TABLE opportunities DROP COLUMN posted_at_kind"
        )
    )
