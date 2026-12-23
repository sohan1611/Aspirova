"""Add privacy-preserving daily funnel counters."""

import sqlalchemy as sa
from alembic import op

revision = "ca67bd3e2041"
down_revision = "d4e7c2a9b6f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "funnel_daily",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("event", sa.Text(), primary_key=True),
        sa.Column("source", sa.Text(), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("funnel_daily")
