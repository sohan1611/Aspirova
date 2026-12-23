"""Print anonymous funnel totals by event and source for the last N UTC days."""

import argparse
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.db import make_engine
from core.funnel import RETENTION_DAYS
from core.models import FunnelDaily
from scripts.cli import positive_int


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", default=28, type=positive_int)
    args = parser.parse_args()
    if args.days > RETENTION_DAYS:
        parser.error(f"--days must be at most {RETENTION_DAYS}")
    today = datetime.now(UTC).date()
    start = today - timedelta(days=args.days - 1)
    with Session(make_engine()) as db:
        rows = db.execute(
            select(FunnelDaily.event, FunnelDaily.source, func.sum(FunnelDaily.count))
            .where(FunnelDaily.day.between(start, today))
            .group_by(FunnelDaily.event, FunnelDaily.source)
            .order_by(FunnelDaily.event, FunnelDaily.source)
        ).all()

    print(f"UTC {start} to {today}")
    print("event	source	count")
    for event, source, count in rows:
        print(f"{event}	{source}	{count}")


if __name__ == "__main__":
    main()
