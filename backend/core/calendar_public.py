"""Public, range-based hiring calendar over the existing programme registry."""

import calendar as month_calendar
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from core.programme_labels import PROGRAMME_CATEGORY_LABELS
from core.hiring_calendar import (
    IST,
    DeadlinePrecision,
    ROWS,
    SLUG_BY_ROW_ID,
    at_day,
    calendar_metadata,
    hard_closing,
    has_rolling_deadline,
    legacy_boundary_precision,
    official_status,
    parse_calendar_date,
    recurrence_is_official,
    recurrence_windows,
    source_window,
)
from core.models import Programme, ProgrammeEdition
from core.entity_search import match_programme

STATUS_LABELS = {
    "expected": "Tentative · historical trend",
    "announced": "Official",
    "open": "Open now",
    "closed": "Closed",
}


class CalendarProgramme(BaseModel):
    slug: str
    name: str
    organiser: str
    category: str
    category_label: str
    url: str
    eligibility: str | None
    country: str | None
    geography: str | None


class CalendarEdition(BaseModel):
    year: int
    status: str
    status_label: str
    opens_at: datetime | None
    closes_at: datetime | None
    opens_precision: Literal["day", "month"] | None
    closes_precision: DeadlinePrecision | None
    closes_timezone: str | None = None
    opens_until: datetime | None = None
    closes_from: datetime | None = None
    basis: Literal["official", "tentative"]


class CalendarMetadata(BaseModel):
    how_to_apply: str | None = None
    event_window: str | None = None
    source_url: str | None = None
    source_checked_on: str | None = None
    rolling_reason: str | None = None
    rolling_kind: str | None = None
    deadline_rolling: bool = False
    source_cycle_year: int | None = None
    row_id: str | None = None
    prep_tip: str | None = None
    hiring_mode: str | None = None
    career_linkage: str | None = None
    duration_start: str | None = None
    verification_note: str | None = None
    confidence: str | None = None
    opening_text: str | None = None
    deadline_text: str | None = None


class CalendarItem(BaseModel):
    id: str
    programme: CalendarProgramme
    edition: CalendarEdition
    metadata: CalendarMetadata
    verified_at: datetime | None
    is_open_now: bool


class CalendarMonth(BaseModel):
    month: str
    count: int


class CalendarResponse(BaseModel):
    from_date: date = Field(serialization_alias="from")
    to_date: date = Field(serialization_alias="to")
    items: list[CalendarItem]
    rolling: list[CalendarItem]
    months: list[CalendarMonth]


def _month_bound(meta: dict, edition: ProgrammeEdition, field: str) -> datetime | None:
    if not meta:
        return None
    row = ROWS[meta["row_id"]]
    parsed = parse_calendar_date(
        row["application_open" if field == "opens_at" else "registration_deadline"]
    )
    stored = getattr(edition, field)
    source_boundary = parsed.start if field == "opens_at" else parsed.end
    if (
        stored is None
        or source_boundary is None
        or stored.astimezone(IST).month != source_boundary.month
    ):
        return None
    value = parsed.end if field == "opens_at" else parsed.start
    if value is None:
        return None
    year = value.year + edition.year - meta["cycle_year"]
    return value.replace(
        year=year, day=min(value.day, month_calendar.monthrange(year, value.month)[1])
    )


def _item(
    programme: Programme,
    edition: ProgrammeEdition,
    meta: dict,
    *,
    opening: datetime | None,
    closing: datetime | None,
    now: datetime,
    occurrence: int = 0,
    rolling: bool = False,
) -> CalendarItem:
    rule = meta.get("recurrence")
    official_rule = bool(rule and recurrence_is_official(meta))
    # Standing rules generate occurrences independently of the stored aggregate.
    stored_precision = edition.closes_precision if not rule else None
    deadline_rolling = has_rolling_deadline(meta, edition.notes)
    status = edition.status
    if rule:
        # Occurrences use the rule's provenance, including older expected editions.
        status = "announced" if official_rule else "expected"
    status = official_status(
        status,
        opening,
        None if deadline_rolling else hard_closing(closing, stored_precision),
        now,
    )
    source = source_window(SLUG_BY_ROW_ID[meta["row_id"]]) if meta else {}
    precision = {}
    for field, value in (("opens_at", opening), ("closes_at", closing)):
        precision[field] = legacy_boundary_precision(
            field,
            value,
            status=status,
            notes=edition.notes,
            source=source,
            rule=rule,
            official_rule=official_rule,
        )
    if (closing is not None or stored_precision == "unknown") and stored_precision is not None:
        precision["closes_at"] = stored_precision
    is_open = status == "open" and not rolling
    label = "Rolling" if rolling and status != "closed" else STATUS_LABELS[status]
    return CalendarItem(
        id=f"{programme.slug}:{edition.year}:{occurrence}",
        programme=CalendarProgramme(
            slug=programme.slug,
            name=programme.name,
            organiser=programme.organiser,
            category=programme.category,
            category_label=PROGRAMME_CATEGORY_LABELS.get(programme.category, programme.category),
            url=programme.url,
            eligibility=programme.eligibility,
            country=programme.country,
            geography=meta.get("geography", programme.country),
        ),
        edition=CalendarEdition(
            year=edition.year,
            status=status,
            status_label=label,
            opens_at=opening,
            closes_at=closing,
            opens_precision=precision["opens_at"],
            closes_precision=precision["closes_at"],
            closes_timezone=edition.closes_timezone if closing and not rule else None,
            opens_until=(
                _month_bound(meta, edition, "opens_at")
                if precision["opens_at"] == "month" and not rule
                else None
            ),
            closes_from=(
                _month_bound(meta, edition, "closes_at")
                if precision["closes_at"] == "month" and not rule
                else None
            ),
            basis="tentative" if status == "expected" else "official",
        ),
        metadata=CalendarMetadata(
            source_cycle_year=meta.get("cycle_year"),
            **{
                key: value
                for key, value in meta.items()
                if key in CalendarMetadata.model_fields and key != "deadline_rolling"
            },
            deadline_rolling=deadline_rolling,
        ),
        verified_at=edition.verified_at,
        is_open_now=is_open,
    )


def _range_closing(closing: datetime | None, zone: str | None) -> datetime | None:
    # Calendar filters use dates. Keep the official day even if the actual
    # instant lands on an adjacent date in the calendar's default timezone.
    return (
        at_day(closing.astimezone(ZoneInfo(zone)).date(), end=True) if closing and zone else closing
    )


def build_calendar(
    programmes: list[Programme],
    start: date,
    end: date,
    *,
    categories: list[str],
    statuses: list[str],
    q: str,
    now: datetime,
) -> CalendarResponse:
    items, rolling = [], []
    start_at, end_at = at_day(start), at_day(end, end=True)
    for programme in programmes:
        if categories and programme.category not in categories:
            continue
        if q and not match_programme(
            q, slug=programme.slug, name=programme.name, organiser=programme.organiser
        ):
            continue
        meta = calendar_metadata(programme.slug, programme.name, programme.organiser)
        editions = [edition for edition in programme.editions if edition.status in STATUS_LABELS]
        if meta.get("recurrence") and editions:
            by_year = {edition.year: edition for edition in editions}
            latest = max(editions, key=lambda edition: edition.year)
            # The standing rule also determines the basis of unsaved years.
            editions = [
                by_year.get(year)
                or ProgrammeEdition(
                    year=year,
                    status="announced" if recurrence_is_official(meta) else "expected",
                    verified_at=latest.verified_at,
                )
                for year in range(start.year, min(end.year + 1, 9999) + 1)
            ]
        source_rolling = bool(meta and source_window(SLUG_BY_ROW_ID[meta["row_id"]])["rolling"])
        latest_year = max((edition.year for edition in editions), default=0)
        application_offset = meta.get("cycle_year", 2027) - 2027
        rolling_year = max(
            (
                edition.year
                for edition in editions
                if start.year <= edition.year - application_offset <= end.year
            ),
            default=latest_year,
        )
        for edition in editions:
            if source_rolling and edition.opens_at is None and edition.closes_at is None:
                if edition.year != rolling_year:
                    continue
                item = _item(
                    programme, edition, meta, opening=None, closing=None, now=now, rolling=True
                )
                if (
                    not statuses
                    or item.edition.status in statuses
                    and item.edition.status != "open"
                ):
                    rolling.append(item)
                continue
            windows = (
                recurrence_windows(edition.year, meta["recurrence"])
                if meta.get("recurrence")
                else [(edition.opens_at, edition.closes_at)]
            )
            for index, (opening, closing) in enumerate(windows):
                if opening is None and closing is None:
                    continue
                # A published opening can stay live while country-specific
                # cutoffs are unpublished. Exact discovered cutoffs still win.
                unpublished = (
                    meta.get("unpublished_cutoff")
                    and has_rolling_deadline(meta, edition.notes)
                    and edition.status in {"announced", "open"}
                )
                if unpublished:
                    closing = None
                range_closing = _range_closing(
                    closing, edition.closes_timezone if not meta.get("recurrence") else None
                )
                right = end_at if unpublished else range_closing or opening
                if (opening or range_closing) > end_at or right < start_at:
                    continue
                item = _item(
                    programme,
                    edition,
                    meta,
                    opening=opening,
                    closing=closing,
                    now=now,
                    occurrence=index,
                )
                if not statuses or item.edition.status in statuses:
                    items.append(item)
    items.sort(
        key=lambda item: (
            item.edition.opens_at or item.edition.closes_at,
            item.programme.name,
            item.id,
        )
    )
    rolling.sort(key=lambda item: item.programme.name.casefold())
    months = []
    month = start.replace(day=1)
    while month <= end:
        last = month.replace(day=month_calendar.monthrange(month.year, month.month)[1])
        left, right = at_day(max(start, month)), at_day(min(end, last), end=True)
        count = sum(
            (
                item.edition.opens_at
                or _range_closing(item.edition.closes_at, item.edition.closes_timezone)
            )
            <= right
            and (
                end_at
                if item.edition.closes_at is None and item.edition.status == "open"
                else _range_closing(item.edition.closes_at, item.edition.closes_timezone)
                or item.edition.opens_at
            )
            >= left
            for item in items
        )
        months.append(CalendarMonth(month=month.strftime("%Y-%m"), count=count))
        if last >= end:
            break
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return CalendarResponse(
        from_date=start, to_date=end, items=items, rolling=rolling, months=months
    )


def default_calendar_window(today: date) -> tuple[date, date]:
    """The page's next12 period: today through the day before its anniversary."""
    anniversary = today.replace(
        year=today.year + 1,
        day=min(today.day, month_calendar.monthrange(today.year + 1, today.month)[1]),
    )
    return today, anniversary - timedelta(days=1)


def current_calendar_item(programme: Programme, now: datetime) -> CalendarItem | None:
    """One current/next occurrence, retaining Calendar's precision and provenance."""
    start, end = default_calendar_window(now.date())
    calendar = build_calendar([programme], start, end, categories=[], statuses=[], q="", now=now)
    candidates = calendar.items + calendar.rolling
    if candidates:
        return min(
            candidates,
            key=lambda item: (
                {"open": 0, "announced": 1, "expected": 2, "closed": 3}[item.edition.status],
                item.edition.opens_at or item.edition.closes_at or now,
                item.id,
            ),
        )
    # Registry-only programmes and editions outside the next12 period still
    # have a canonical result. Match the Programme page's latest edition rule.
    edition = max(
        (edition for edition in programme.editions if edition.status in STATUS_LABELS),
        key=lambda edition: edition.year,
        default=None,
    )
    if edition is None:
        return None
    return _item(
        programme,
        edition,
        calendar_metadata(programme.slug, programme.name, programme.organiser),
        opening=edition.opens_at,
        closing=edition.closes_at,
        now=now,
    )
