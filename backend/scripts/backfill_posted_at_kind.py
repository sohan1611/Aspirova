"""Classify existing posting dates. Dry run by default. Requires DATABASE_URL."""

import argparse
import os
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Text, case, cast, create_engine, or_, select, update
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core import models
from core.posting_dates import (
    MAX_POSTED_AT_SKEW,
    MIN_POSTED_AT,
    SOURCE_POSTED_AT_KIND,
    sanitize_posting_date,
)

BATCH_SIZE = 1_000


def classify_row(
    source: str | None,
    posted_at: datetime | None,
    kind: str | None,
    meta: dict | None,
    *,
    now: datetime,
    raw_value: str | None = None,
) -> dict[str, Any]:
    if posted_at is None and raw_value is None:
        return {}
    date, date_meta = sanitize_posting_date(posted_at, raw_value, meta, now=now)
    if date is None:
        return {"posted_at": None, "posted_at_kind": None, "meta": date_meta}
    if kind is None:
        return {"posted_at_kind": SOURCE_POSTED_AT_KIND.get(source or "", "unknown")}
    return {}


def backfill(bind: Engine, *, apply: bool = False) -> dict[str, int]:
    opportunity = models.Opportunity
    now = datetime.now(UTC)
    date = opportunity.posted_at
    invalid = or_(date < MIN_POSTED_AT, date > now + MAX_POSTED_AT_SKEW)
    cursor = 0
    counts = {"pending": 0, "invalid": 0, "updated": 0}
    while True:
        with bind.connect().execution_options(postgresql_readonly=not apply) as connection:
            with connection.begin(), Session(bind=connection) as session:
                connection.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
                query = (
                    select(
                        opportunity.id,
                        opportunity.primary_source,
                        # Invalid timestamps may include infinities or dates outside Python's range.
                        case((invalid, None), else_=date).label("posted_at"),
                        opportunity.posted_at_kind,
                        opportunity.meta,
                        case((invalid, cast(date, Text))).label("raw_posted_at"),
                    )
                    .where(
                        opportunity.id > cursor,
                        date.is_not(None),
                        or_(opportunity.posted_at_kind.is_(None), invalid),
                    )
                    .order_by(opportunity.id)
                    .limit(BATCH_SIZE)
                )
                if apply:
                    query = query.with_for_update(of=opportunity)
                rows = session.execute(query).all()
                if not rows:
                    return counts
                changes = []
                for row in rows:
                    fields = classify_row(
                        row.primary_source,
                        row.posted_at,
                        row.posted_at_kind,
                        row.meta,
                        now=now,
                        raw_value=row.raw_posted_at,
                    )
                    if fields:
                        changes.append({"id": row.id, **fields})
                        counts["invalid"] += "posted_at" in fields
                counts["pending"] += len(changes)
                if apply and changes:
                    session.execute(update(opportunity), changes)
                    counts["updated"] += len(changes)
                cursor = rows[-1].id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Commit updates in batches")
    args = parser.parse_args()
    try:
        url = make_url(os.environ.get("DATABASE_URL", ""))
        if url.drivername in {"postgres", "postgresql"}:
            url = url.set(drivername="postgresql+psycopg")
        if url.get_backend_name() != "postgresql":
            raise ValueError("A PostgreSQL connection is required")
        engine = create_engine(url, connect_args={"connect_timeout": 10})
        try:
            result = backfill(engine, apply=args.apply)
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError):
        parser.exit(
            2, "Posting-date backfill stopped. Check DATABASE_URL and database availability.\n"
        )
    print(" ".join(f"{key}={value}" for key, value in result.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
