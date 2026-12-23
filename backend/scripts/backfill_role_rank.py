"""Fill role ranks or derive listing quality in short transactions.

From backend/, with DATABASE_URL explicitly set to the database you choose:
    uv run python -m scripts.backfill_role_rank --dry-run
    uv run python -m scripts.backfill_role_rank --batch 2000

    uv run python -m scripts.backfill_role_rank --listing-quality --batch 500

Apply the migration first. This script leaves titles and source metadata intact.
"""

import argparse
import os

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer

from core import models
from pipeline.revalidate import notify_changed

LOCK_TIMEOUT = "3s"
STATEMENT_TIMEOUT = "30s"


def _set_timeouts(session: Session) -> None:
    session.connection().exec_driver_sql(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    session.connection().exec_driver_sql(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")


def backfill_role_rank(
    bind: Engine | Connection,
    *,
    batch: int = 1000,
    dry_run: bool = False,
    include_inactive: bool = False,
) -> dict[str, int]:
    if batch < 1:
        raise ValueError("batch must be positive")
    opportunity = models.Opportunity
    scope = [opportunity.role_rank.is_(None)]
    if not include_inactive:
        scope.append(opportunity.status == "active")
    updated = 0
    if not dry_run:
        while True:
            # A new Session per batch commits and releases its locks promptly.
            # Savepoint joining lets tests roll all batches back on their connection.
            with (
                Session(bind, join_transaction_mode="create_savepoint") as session,
                session.begin(),
            ):
                _set_timeouts(session)
                ids = session.scalars(
                    select(opportunity.id)
                    .where(*scope)
                    .order_by(opportunity.id)
                    .limit(batch)
                    .with_for_update()
                ).all()
                if not ids:
                    break
                changed_slugs = session.scalars(
                    update(opportunity)
                    .where(opportunity.id.in_(ids), opportunity.role_rank.is_(None))
                    .values(
                        role_rank=func.opportunity_role_rank(
                            opportunity.title, opportunity.category, opportunity.meta
                        )
                    )
                    .execution_options(synchronize_session=False)
                    .returning(opportunity.slug)
                ).all()
                updated += len(changed_slugs)
            if isinstance(bind, Engine) and changed_slugs:
                notify_changed(changed_slugs)
    with Session(bind, join_transaction_mode="create_savepoint") as session, session.begin():
        _set_timeouts(session)
        remaining = session.scalar(select(func.count()).select_from(opportunity).where(*scope))
    counts = {"updated": updated, "remaining_null": remaining}
    print(f"rows_updated={updated} remaining_null={remaining}", flush=True)
    return counts


def backfill_listing_quality(
    bind: Engine | Connection,
    *,
    batch: int = 500,
    dry_run: bool = False,
    include_inactive: bool = False,
) -> dict[str, int]:
    """Store quality and additive campus facts. The trigger refreshes changed ranks."""
    from core.listing_quality import QUALITY_VERSION, findings

    if batch < 1:
        raise ValueError("batch must be positive")
    opportunity = models.Opportunity
    scope = [opportunity.listing_quality["v"].as_integer().is_distinct_from(QUALITY_VERSION)]
    if not include_inactive:
        scope.append(opportunity.status == "active")
    updated = 0
    cursor = 0
    while not dry_run:
        with (
            Session(bind, join_transaction_mode="create_savepoint") as session,
            session.begin(),
        ):
            _set_timeouts(session)
            rows = session.scalars(
                select(opportunity)
                .options(defer(opportunity.embedding))
                .where(*scope, opportunity.id > cursor)
                .order_by(opportunity.id)
                .limit(batch)
                .with_for_update()
            ).all()
            if not rows:
                break
            changed_slugs = []
            for row in rows:
                before = row.listing_quality
                before_campus = (row.eligibility_facts or {}).get("campuses")
                if not models.refresh_listing_quality_for_opportunity(row):
                    continue
                models.refresh_campus_for_opportunity(row)
                if (
                    findings(before, row.meta, severity="conflict")
                    != findings(row.listing_quality, row.meta, severity="conflict")
                    or (before or {}).get("experienced_role")
                    != row.listing_quality["experienced_role"]
                    or before_campus != (row.eligibility_facts or {}).get("campuses")
                ):
                    changed_slugs.append(row.slug)
                updated += 1
            cursor = rows[-1].id
        if isinstance(bind, Engine) and changed_slugs:
            notify_changed(changed_slugs)
    with Session(bind, join_transaction_mode="create_savepoint") as session, session.begin():
        _set_timeouts(session)
        remaining = session.scalar(select(func.count()).select_from(opportunity).where(*scope))
    print(f"quality_rows_updated={updated} remaining={remaining}", flush=True)
    return {"updated": updated, "remaining": remaining}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, default=1000)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--listing-quality", action="store_true", help="also derive validation and campus evidence"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="also fill closed/withdrawn rows (not needed for ranking)",
    )
    args = parser.parse_args()
    if args.batch < 1:
        parser.error("--batch must be positive")
    if not os.environ.get("DATABASE_URL", "").strip():
        parser.error("Set DATABASE_URL explicitly to the database you choose")

    from core.config import get_settings
    from core.db import make_engine

    get_settings.cache_clear()
    engine = make_engine()
    try:
        run = backfill_listing_quality if args.listing_quality else backfill_role_rank
        run(engine, batch=args.batch, dry_run=args.dry_run, include_inactive=args.all)
    except SQLAlchemyError:
        # Driver exceptions may contain credentials; keep them out of output.
        parser.exit(1, "Backfill query failed; completed batches remain committed.\n")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
