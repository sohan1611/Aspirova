"""Public, range-based hiring calendar over the existing programme registry."""

import calendar as month_calendar
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from core.calendar_reviews import CalendarConfirmation
from core.programme_labels import PROGRAMME_CATEGORY_LABELS
from core.hiring_calendar import (
    IST,
    IST_NAME,
    DeadlinePrecision,
    ROWS,
    SLUG_BY_ROW_ID,
    at_day,
    calendar_closing_boundary,
    calendar_metadata,
    calendar_opening_boundary,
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
    opens_precision: DeadlinePrecision = "unknown"
    closes_precision: DeadlinePrecision = "unknown"
    # Null means the source states no zone.
    opens_timezone: str | None = None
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
    reviewed_date_text: str | None = None
    opening_text: str | None = None
    deadline_text: str | None = None


class CalendarItem(BaseModel):
    id: str
    programme: CalendarProgramme
    edition: CalendarEdition
    metadata: CalendarMetadata
    verified_at: datetime | None
    last_positive_confirmation: date | None = None
    confirmation_method: CalendarConfirmation | None = None
    confirmation_status: Literal[
        "confirmed_current", "historical_trend", "official_rule", "unconfirmed"
    ] = "unconfirmed"
    public_status: Literal[
        "confirmed_current",
        "historical_trend",
        "official_rule",
        "unconfirmed",
        "source_unreachable",
        "source_closed",
    ] = "unconfirmed"
    source_issue_since: date | None = None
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
    last_source_check_on: date | None = None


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
    source_evidence: dict | None = None,
) -> CalendarItem:
    rule = meta.get("recurrence")
    official_rule = bool(rule and recurrence_is_official(meta))
    # Standing rules generate occurrences independently of the stored aggregate.
    stored_precision = edition.closes_precision if not rule else rule["precision"]
    deadline_rolling = has_rolling_deadline(meta, edition.notes)
    status = edition.status
    if rule:
        # Occurrences use the rule's provenance, including older expected editions.
        status = "announced" if official_rule else "expected"
    status = official_status(
        status,
        opening,
        # A standing rule's stated months are its real window, not an estimate.
        None if deadline_rolling else hard_closing(closing, None if rule else stored_precision),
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
    evidence = edition.calendar_evidence or {}
    opening_zone = evidence.get("opens_timezone")
    if opening is not None and not rule:
        precision["opens_at"] = evidence.get("opens_precision") or precision["opens_at"]
        if edition.year == meta.get("cycle_year") and opening == source.get("opens_at"):
            opening_zone = opening_zone or source.get("opens_timezone")
            precision["opens_at"] = source.get("opens_precision") or precision["opens_at"]
    closing_zone = edition.closes_timezone if closing and not rule else None
    if closing_zone == IST_NAME and edition.closes_source_text:
        parsed = parse_calendar_date(edition.closes_source_text)
        if parsed.precision == "day" and parsed.timezone is None:
            closing_zone = None
    calendar_status = evidence.get("confirmation_status")
    confirmation = evidence.get("confirmation_method")
    if official_rule and not confirmation:
        calendar_status = "official_rule"
    if not calendar_status:
        if status == "expected":
            calendar_status = "historical_trend" if opening or closing else "unconfirmed"
        elif (
            not official_rule
            and edition.year == meta.get("cycle_year")
            and source.get("status") in {"open", "announced", "closed"}
            and meta.get("source_checked_on")
            and meta.get("source_url")
        ):
            calendar_status = "confirmed_current"
            confirmation = {
                "method": "manual_review",
                "source_url": meta["source_url"],
                "date": meta["source_checked_on"],
            }
        else:
            calendar_status = "official_rule" if official_rule else "unconfirmed"
    review = evidence.get("manual_review") or {}
    observed = source_evidence or evidence
    source_status = observed.get("source_status")
    public_status = (
        source_status
        if source_status in {"source_closed", "source_unreachable"}
        else calendar_status
    )
    is_open = status == "open" and not rolling and source_status != "source_closed"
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
            opens_precision=precision["opens_at"] or "unknown",
            closes_precision=precision["closes_at"] or "unknown",
            opens_timezone=opening_zone,
            closes_timezone=closing_zone,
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
            source_url=confirmation["source_url"] if confirmation else meta.get("source_url"),
            source_checked_on=observed.get("source_checked_on") or meta.get("source_checked_on"),
            verification_note=review.get("note") or meta.get("verification_note"),
            reviewed_date_text=review.get("date_text"),
            **{
                key: value
                for key, value in meta.items()
                if key in CalendarMetadata.model_fields
                and key
                not in {
                    "deadline_rolling",
                    "source_url",
                    "source_checked_on",
                    "verification_note",
                }
            },
            deadline_rolling=deadline_rolling,
        ),
        verified_at=edition.verified_at,
        last_positive_confirmation=confirmation["date"] if confirmation else None,
        confirmation_method=confirmation,
        confirmation_status=calendar_status,
        public_status=public_status,
        source_issue_since=observed.get("source_issue_since"),
        is_open_now=is_open,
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
    last_source_check_on = None
    start_at, end_at = at_day(start), at_day(end, end=True)
    for programme in programmes:
        for edition in programme.editions:
            checked = (edition.calendar_evidence or {}).get("source_checked_on")
            if checked and (last_source_check_on is None or checked > last_source_check_on):
                last_source_check_on = checked
        if categories and programme.category not in categories:
            continue
        if q and not match_programme(
            q, slug=programme.slug, name=programme.name, organiser=programme.organiser
        ):
            continue
        meta = calendar_metadata(programme.slug, programme.name, programme.organiser)
        editions = [edition for edition in programme.editions if edition.status in STATUS_LABELS]
        source_evidence = next(
            (e.calendar_evidence for e in editions if e.year == meta.get("cycle_year")), None
        )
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
            reviewed = (edition.calendar_evidence or {}).get("manual_review") or {}
            if (source_rolling or reviewed.get("corrected_dates")) and (
                edition.opens_at is None and edition.closes_at is None
            ):
                if edition.year != rolling_year and not reviewed.get("corrected_dates"):
                    continue
                item = _item(
                    programme,
                    edition,
                    meta,
                    opening=None,
                    closing=None,
                    now=now,
                    rolling=True,
                    source_evidence=source_evidence,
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
                range_closing = calendar_closing_boundary(
                    closing, edition.closes_timezone if not meta.get("recurrence") else None
                )
                opening_zone = (edition.calendar_evidence or {}).get("opens_timezone")
                range_opening = calendar_opening_boundary(opening, opening_zone)
                right = end_at if unpublished else range_closing or range_opening
                if (range_opening or range_closing) > end_at or right < start_at:
                    continue
                item = _item(
                    programme,
                    edition,
                    meta,
                    opening=opening,
                    closing=closing,
                    now=now,
                    occurrence=index,
                    source_evidence=source_evidence,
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
                calendar_opening_boundary(item.edition.opens_at, item.edition.opens_timezone)
                or calendar_closing_boundary(item.edition.closes_at, item.edition.closes_timezone)
            )
            <= right
            and (
                end_at
                if item.edition.closes_at is None and item.edition.status == "open"
                else calendar_closing_boundary(item.edition.closes_at, item.edition.closes_timezone)
                or calendar_opening_boundary(item.edition.opens_at, item.edition.opens_timezone)
            )
            >= left
            for item in items
        )
        months.append(CalendarMonth(month=month.strftime("%Y-%m"), count=count))
        if last >= end:
            break
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return CalendarResponse(
        from_date=start,
        to_date=end,
        items=items,
        rolling=rolling,
        months=months,
        last_source_check_on=last_source_check_on,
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
