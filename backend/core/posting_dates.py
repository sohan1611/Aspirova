"""Source provenance and validation for the displayed posting timestamp."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypedDict

PostedAtKind = Literal["published", "updated", "first_seen", "unknown"]
MIN_POSTED_AT = datetime(2000, 1, 1, tzinfo=UTC)
MAX_POSTED_AT_SKEW = timedelta(hours=24)

# What each adapter historically stored, also the default for new parses.
# Greenhouse first_published and the Workday postedOn fallback override this.
SOURCE_POSTED_AT_KIND: dict[str, PostedAtKind] = {
    "amazon": "published",
    "arbeitnow": "published",
    "ashby": "published",
    "drdo": "published",
    "github_lists": "published",
    "greenhouse": "updated",
    "hackerearth": "unknown",  # event start
    "himalayas": "published",
    "isro": "published",
    "jobicy": "published",
    "keka": "published",
    "lever": "published",
    "meity_careers": "published",
    "nic_dii": "unknown",  # programme launch
    "recruitee": "published",
    "remoteok": "published",
    "smartrecruiters": "published",
    "unstop": "published",
    "workable": "published",
    "workday": "unknown",  # CXS startDate or approximate postedOn; legacy rows cannot distinguish
}


class PostingDateFields(TypedDict):
    posted_at: datetime | None
    posted_at_kind: PostedAtKind | None
    source_posted_at: Any


def first_date_value(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def posting_date_fields(
    source: str,
    value: Any,
    parser: Callable[[Any], datetime | None] = datetime.fromisoformat,
    *,
    kind: PostedAtKind | None = None,
) -> PostingDateFields:
    posted_at = None
    if value is not None:
        try:
            posted_at = parser(value)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return {
        "posted_at": posted_at,
        # Keep the origin of a rejected value during normalization. Ingestion
        # writes a kind only when the timestamp itself is usable.
        "posted_at_kind": (kind or SOURCE_POSTED_AT_KIND[source]) if value is not None else None,
        "source_posted_at": value,
    }


def sanitize_posting_date(
    posted_at: datetime | None, raw_value: Any, meta: dict | None, *, now: datetime
) -> tuple[datetime | None, dict | None]:
    if posted_at is not None:
        if posted_at.tzinfo is None:
            posted_at = posted_at.replace(tzinfo=UTC)
        if MIN_POSTED_AT <= posted_at <= now + MAX_POSTED_AT_SKEW:
            return posted_at, meta
        if raw_value is None:
            raw_value = posted_at.isoformat()
    if raw_value is not None:
        meta = {**(meta or {}), "raw_posted_at": raw_value}
    return None, meta
