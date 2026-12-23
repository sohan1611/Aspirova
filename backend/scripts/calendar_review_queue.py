"""Print calendar rows needing review. Reads the registry and opens no source pages."""

import argparse
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select, text, tuple_
from sqlalchemy.orm import Session, selectinload

from core.calendar_public import current_calendar_item
from core.db import make_engine
from core.hiring_calendar import CALENDAR_META, IST, META_BY_NAME, calendar_zone
from core.models import Programme, ProgrammeEdition

IMMINENT_DAYS = 45
# Organisers move deadlines, so an upcoming one is checked again after this long.
RECHECK_DAYS = 14


def review_queue(programmes: list[Programme], *, now: datetime) -> list[dict]:
    """Rank by distance to the nearest stated or estimated boundary."""
    queue = []
    today = now.astimezone(IST).date()
    for programme in programmes:
        item = current_calendar_item(programme, now)
        if item is None or item.metadata.row_id is None:
            continue
        edition = item.edition
        boundaries = []
        for label in ("opens", "closes"):
            if label == "closes" and item.metadata.deadline_rolling:
                continue
            value = getattr(edition, f"{label}_at")
            if value is not None and getattr(edition, f"{label}_precision") != "unknown":
                zone = calendar_zone(getattr(edition, f"{label}_timezone"))
                boundaries.append(value.astimezone(zone).date())
        nearest = min(boundaries, key=lambda day: (abs((day - today).days), day), default=None)
        imminent = item.is_open_now or any(
            today <= day <= today + timedelta(days=IMMINENT_DAYS) for day in boundaries
        )
        confirmed_on = item.last_positive_confirmation
        recheck = imminent and (confirmed_on is None or (today - confirmed_on).days > RECHECK_DAYS)
        settled = item.public_status == "official_rule" or (
            item.public_status == "confirmed_current" and not recheck
        )
        if settled and edition.status != "closed":
            continue
        queue.append(
            {
                "slug": programme.slug,
                "year": edition.year,
                "status": item.public_status,
                "nearest": nearest,
                "imminent": imminent,
                "url": item.metadata.source_url or programme.url,
            }
        )
    return sorted(
        queue,
        key=lambda row: (
            not row["imminent"],
            abs((row["nearest"] - today).days) if row["nearest"] else float("inf"),
            row["slug"],
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, help="Evaluate on this calendar day.")
    args = parser.parse_args()
    now = datetime.now(IST)
    if args.as_of:
        now = datetime.combine(args.as_of, datetime.min.time(), IST)
    query = (
        select(Programme)
        .options(selectinload(Programme.editions.and_(ProgrammeEdition.year >= now.year - 1)))
        .where(
            Programme.is_active.is_(True),
            or_(
                Programme.slug.in_(CALENDAR_META),
                tuple_(func.lower(Programme.name), func.lower(Programme.organiser)).in_(
                    list(META_BY_NAME)
                ),
            ),
        )
    )
    with Session(make_engine()) as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        queue = review_queue(list(session.scalars(query)), now=now)
    for row in queue:
        flag = "imminent" if row["imminent"] else "review"
        print(
            f"{flag}\t{row['nearest'] or '-'}\t{row['slug']}\t{row['year']}\t{row['status']}\t{row['url']}"
        )


if __name__ == "__main__":
    main()
