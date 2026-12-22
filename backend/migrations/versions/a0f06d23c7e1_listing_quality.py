"""Add stored listing quality, a conflict flag, and description evidence in role rank.

The flag is a plain column because every feed filters on it: reading the JSON per row
roughly doubled a 26,000-row count.
"""

from alembic import op

revision = "a0f06d23c7e1"
down_revision = "ea1c7d4b9f26"
branch_labels = None
depends_on = None


# Frozen copy of core.listing_quality.CONFLICT_CODES at this revision.
_CONFLICT = """
            NEW.listing_conflict := (
                SELECT coalesce(bool_or(CASE decision ->> 'state'
                    WHEN 'confirmed'
                        THEN coalesce(decision -> 'finding' ->> 'severity' = 'conflict', false)
                    WHEN 'clear' THEN false
                    ELSE coalesce(NEW.listing_quality -> 'issues' @> jsonb_build_array(
                        jsonb_build_object('code', code, 'severity', 'conflict')), false)
                END), false)
                FROM (
                    SELECT code, NEW.meta -> 'listing_quality_overrides' -> code AS decision
                    FROM unnest(ARRAY[
                        'past_year_title', 'seniority_conflict', 'category_conflict'
                    ]) AS code
                ) AS decisions
            );
"""


def _set_rank_trigger(*, quality: bool) -> None:
    connection = op.get_bind()
    rank = "opportunity_role_rank(NEW.title, NEW.category, NEW.meta)"
    if quality:
        decision = "(NEW.meta -> 'listing_quality_overrides' -> 'seniority_conflict')"
        rank = f"""
            CASE WHEN NEW.listing_quality ->> 'experienced_role' IS NOT NULL
                OR CASE WHEN {decision} ->> 'state' = 'confirmed'
                    THEN {decision} -> 'finding' ->> 'severity' = 'conflict'
                    ELSE (
                    NEW.listing_quality -> 'issues' @>
                      '[{{"code":"seniority_conflict","severity":"conflict"}}]'::jsonb
                    AND NOT coalesce(
                        {decision} ->> 'state' = 'clear', false
                    )
                    ) END
            THEN 2 ELSE {rank} END
        """
    connection.exec_driver_sql(f"""
        CREATE OR REPLACE FUNCTION set_opportunity_role_rank() RETURNS trigger
        LANGUAGE plpgsql AS $trigger$
        BEGIN
            NEW.role_rank := {rank};
{_CONFLICT if quality else ""}            RETURN NEW;
        END;
        $trigger$
    """)
    columns = "title, category, meta, listing_quality" if quality else "title, category, meta"
    connection.exec_driver_sql(f"""
        CREATE OR REPLACE TRIGGER opportunities_role_rank
        BEFORE INSERT OR UPDATE OF {columns} ON opportunities
        FOR EACH ROW EXECUTE FUNCTION set_opportunity_role_rank()
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(
        "ALTER TABLE opportunities ADD COLUMN listing_quality jsonb, "
        "ADD COLUMN listing_conflict boolean NOT NULL DEFAULT false"
    )
    _set_rank_trigger(quality=True)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    _set_rank_trigger(quality=False)
    op.execute(
        "ALTER TABLE opportunities DROP COLUMN listing_conflict, DROP COLUMN listing_quality"
    )
