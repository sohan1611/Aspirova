"""Definitions and atomic increments for coarse daily funnel totals."""

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.models import FunnelDaily

Event = Literal[
    "landing",
    "gate",
    "signup",
    "source_click",
    "save",
    "watch",
    "waitlist",
    "return_visit",
    "collection_visit",
    "collection_source_click",
]
CollectionSlug = Literal[
    "summer-2027-internships",
    "paid-remote-student-roles",
    "iit-research-internships",
    "machine-learning-roles",
    "upcoming-hackathons",
]
Source = Literal[
    "direct",
    "search",
    "other",
    "referral",
    "linkedin",
    "instagram",
    "whatsapp",
    "telegram",
    "reddit",
    "email",
    "github",
]
RETENTION_DAYS = 400


def increment(db: Session, event: Event, source: Source | CollectionSlug) -> None:
    statement = insert(FunnelDaily).values(
        day=datetime.now(UTC).date(), event=event, source=source, count=1
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[FunnelDaily.day, FunnelDaily.event, FunnelDaily.source],
            set_={"count": FunnelDaily.count + 1},
        )
    )
