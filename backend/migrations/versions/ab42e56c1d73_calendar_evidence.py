"""Store edition-specific calendar confirmation and source observations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "ab42e56c1d73"
down_revision = "a0f06d23c7e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("programme_editions", sa.Column("calendar_evidence", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("programme_editions", "calendar_evidence")
