"""Validate authored reviews and track calendar evidence separately from liveness."""

from datetime import date
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, HttpUrl, field_validator, model_validator

from core.hiring_calendar import CALENDAR_META, DATA_DIR, parse_calendar_date

ReviewOutcome = Literal[
    "confirmed_current",
    "historical_trend",
    "source_unreachable",
    "source_closed",
    "programme_discontinued",
]


class ReviewDates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opens: str | None = None
    closes: str | None = None

    @field_validator("opens", "closes")
    @classmethod
    def exact_date(cls, text: str | None) -> str | None:
        if text is not None and parse_calendar_date(text).precision not in {"day", "minute"}:
            raise ValueError("Corrected dates require a complete day or zoned time")
        return text


class CalendarReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    reviewed_on: date
    outcome: ReviewOutcome
    official_url: HttpUrl
    note: str
    date_text: str | None
    replacement_source_url: HttpUrl | None = None
    corrected_dates: ReviewDates | None = None

    @field_validator("official_url", "replacement_source_url")
    @classmethod
    def public_url(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value is not None and (value.username is not None or value.password is not None):
            raise ValueError("Evidence URLs must not contain credentials")
        return value

    @model_validator(mode="after")
    def evidence(self) -> "CalendarReview":
        if self.slug not in CALENDAR_META:
            raise ValueError(f"Unknown calendar slug {self.slug}")
        if not self.note.strip() or (self.date_text is not None and not self.date_text.strip()):
            raise ValueError("Notes and supplied date text must be nonempty")
        dates = self.corrected_dates
        if dates is not None:
            if (
                self.outcome != "confirmed_current"
                or not self.date_text
                or not dates.model_fields_set
            ):
                raise ValueError("Date corrections require a current notice and stated evidence")
            if dates.opens and dates.closes:
                if parse_calendar_date(dates.opens).start > parse_calendar_date(dates.closes).end:
                    raise ValueError("Opening occurs after the cutoff")
        return self


def load_calendar_reviews(
    path: Path = DATA_DIR / "calendar_reviews.json",
) -> dict[str, CalendarReview]:
    """Validate every row before import starts."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Calendar reviews must be a list")
    reviews = {}
    for item in raw:
        review = CalendarReview.model_validate(item)
        if review.slug in reviews:
            raise ValueError(f"Duplicate calendar review {review.slug}")
        reviews[review.slug] = review
    return reviews


class CalendarConfirmation(BaseModel):
    method: Literal["page_check", "manual_review"]
    source_url: str
    date: date


def record_source_observation(
    evidence: dict, *, url: str, checked_on: date, liveness: str, error_class: str | None
) -> dict:
    """Persist the start of a consecutive failure independently of date evidence."""
    day = checked_on.isoformat()
    # A site that asks crawlers to stay away is working; people check it by hand.
    state = {
        "alive": "reachable",
        "closed": "source_closed",
        "robots_disallowed": "not_checked_automatically",
    }.get(liveness, "source_unreachable")
    same_failure = evidence.get("source_url") == url and evidence.get("source_status") == state
    since = evidence.get("source_issue_since") if same_failure else None
    return {
        **evidence,
        "source_url": url,
        "source_status": state,
        "source_checked_on": day,
        "source_error": error_class,
        "source_issue_since": (
            since or day if state in {"source_closed", "source_unreachable"} else None
        ),
    }


def set_confirmation(
    evidence: dict, *, method: Literal["page_check", "manual_review"], source_url: str, day: date
) -> dict:
    confirmation = CalendarConfirmation(method=method, source_url=source_url, date=day)
    return {
        **evidence,
        "last_positive_confirmation": day.isoformat(),
        "confirmation_method": confirmation.model_dump(mode="json"),
        "confirmation_status": "confirmed_current",
    }
