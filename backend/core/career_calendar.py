"""One reader's dates: watched programmes, saved listings and their own tasks (N02).

The page, the private feed and the reminders all read ``collect`` so they cannot
disagree. Programme windows come from ``programme_state``, the same snapshot the
watch notices use. A date is only ever placed on a day when its source states one.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import quote

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from core import models
from core.config import get_settings
from core.hiring_calendar import IST, calendar_zone
from core.programme_watches import programme_state
from core.timeutil import as_utc

CONFIRMED_PRECISIONS = {"day", "minute"}
INACTIVE_BOOKMARKS = ("archived", "rejected")
PAST_DAYS = 30
HORIZON_DAYS = 400
MAX_LISTINGS = 300
MAX_FEED_EVENTS = 500
REMINDER_DAYS = 3
REMINDER_PREFERENCE = "career_reminders"
UID_DOMAIN = "aspirova.org"

Kind = Literal["opens", "closes", "listing", "task"]
Reason = Literal["estimate", "month", "rolling", "not_announced", "no_deadline"]


@dataclass(frozen=True)
class Entry:
    """``on`` is an official calendar day; ``at`` is set only for a stated time."""

    uid: str
    kind: Kind
    title: str
    on: date
    at: datetime | None = None
    timezone: str | None = None
    cancelled: bool = False
    changed_at: datetime | None = None
    programme_slug: str | None = None
    edition_year: int | None = None
    calendar_item: str | None = None
    opportunity_slug: str | None = None
    task_id: int | None = None
    context: str | None = None

    @property
    def date_key(self) -> str:
        return self.at.astimezone(UTC).isoformat() if self.at else self.on.isoformat()

    @property
    def path(self) -> str:
        if self.opportunity_slug:
            return f"/opportunity/{quote(self.opportunity_slug, safe='')}"
        if self.calendar_item:
            return f"/calendar?item={quote(self.calendar_item, safe='')}"
        return "/my-calendar"


@dataclass(frozen=True)
class Undated:
    uid: str
    kind: Literal["programme", "listing"]
    title: str
    reason: Reason
    # "YYYY-MM" when the source or its history names a month; never a day.
    month: str | None = None
    programme_slug: str | None = None
    opportunity_slug: str | None = None
    context: str | None = None


@dataclass
class CareerCalendar:
    entries: list[Entry] = field(default_factory=list)
    undated: list[Undated] = field(default_factory=list)


def _uid(name: str) -> str:
    # The same identity the single-event export writes, so importing both gives one event.
    return f"{name}@{UID_DOMAIN}"


def _stated(value: str | None, zone: str | None) -> tuple[date, datetime | None] | None:
    if not value:
        return None
    if len(value) == 10:
        return date.fromisoformat(value), None
    at = as_utc(datetime.fromisoformat(value))
    return at.astimezone(calendar_zone(zone)).date(), at


def _organiser(programme: models.Programme) -> str | None:
    """Names like "Research Internship" mean little without who runs them."""
    organiser = programme.organiser
    return None if organiser.lower() in programme.name.lower() else organiser


def _programme_entries(programme: models.Programme, now: datetime) -> tuple[list[Entry], list]:
    entries, windows = [], programme_state(programme, now=now)["windows"]
    changed = {edition.year: edition.verified_at for edition in programme.editions}
    for window in windows:
        if window["basis"] != "official":
            continue
        for kind in ("opens", "closes"):
            if window[f"{kind}_precision"] not in CONFIRMED_PRECISIONS:
                continue
            zone = window.get(f"{kind}_timezone")
            stated = _stated(window[f"{kind}_at"], zone)
            if stated is None:
                continue
            on, at = stated
            year, occurrence = window["key"].split(":")
            name = f"{programme.slug}-{year}-{occurrence}"
            entries.append(
                Entry(
                    uid=_uid(name if kind == "closes" else f"{name}-opens"),
                    kind=kind,
                    title=programme.name,
                    on=on,
                    at=at,
                    timezone=zone,
                    # The call ended before its published cutoff.
                    cancelled=(
                        kind == "closes"
                        and window["status"] == "closed"
                        and (at > now if at else on > now.astimezone(IST).date())
                    ),
                    changed_at=changed.get(window["year"]),
                    programme_slug=programme.slug,
                    edition_year=window["year"],
                    calendar_item=f"{programme.slug}:{window['key']}",
                    context=_organiser(programme),
                )
            )
    return entries, windows


def _discontinued_entries(programme: models.Programme) -> list[Entry]:
    entries = []
    for edition in programme.editions:
        withdrawn = edition.status == "discontinued" or not programme.is_active
        if not withdrawn or edition.closes_precision not in CONFIRMED_PRECISIONS:
            continue
        if edition.closes_at is None:
            continue
        minute = edition.closes_precision == "minute"
        entries.append(
            Entry(
                uid=_uid(f"{programme.slug}-{edition.year}-0"),
                kind="closes",
                title=programme.name,
                on=edition.closes_at.astimezone(calendar_zone(edition.closes_timezone)).date(),
                at=as_utc(edition.closes_at) if minute else None,
                timezone=edition.closes_timezone,
                cancelled=True,
                changed_at=edition.verified_at,
                programme_slug=programme.slug,
                edition_year=edition.year,
                calendar_item=f"{programme.slug}:{edition.year}:0",
                context=_organiser(programme),
            )
        )
    return entries


def _undated_programme(programme: models.Programme, windows: list[dict], today: date) -> Undated:
    """The one honest line for a watched programme without a confirmed date ahead."""
    reason, month = "not_announced", None
    this_month = today.isoformat()[:7]
    for window in windows:
        if window["status"] == "open" and window["closes_at"] is None:
            reason, month = "rolling", None
            break
        months = sorted(
            value[:7]
            for value in (window["opens_at"], window["closes_at"])
            if value and value[:7] >= this_month
        )
        if months and (month is None or months[0] < month):
            month = months[0]
            reason = "month" if window["basis"] == "official" else "estimate"
    return Undated(
        uid=_uid(f"{programme.slug}-undated"),
        kind="programme",
        title=programme.name,
        reason=reason,
        month=month,
        programme_slug=programme.slug,
        context=_organiser(programme),
    )


def _listing_date(opportunity: models.Opportunity) -> tuple[date, datetime | None, str | None]:
    meta = opportunity.meta if isinstance(opportunity.meta, dict) else {}
    zone = meta.get("deadline_timezone")
    zone = zone if isinstance(zone, str) and zone else None
    deadline = as_utc(opportunity.deadline)
    on = deadline.astimezone(calendar_zone(zone)).date()
    # Most sources publish only a day. A time is shown only when one was recorded.
    timed = meta.get("deadline_precision") in {"minute", "second"}
    return on, deadline if timed else None, zone


def _collect_programmes(
    session: Session, user_id: uuid.UUID, now: datetime, result: CareerCalendar
) -> None:
    today = now.astimezone(IST).date()
    for programme in session.scalars(
        select(models.Programme)
        .join(models.ProgrammeWatch, models.ProgrammeWatch.programme_id == models.Programme.id)
        .options(selectinload(models.Programme.editions))
        .where(models.ProgrammeWatch.user_id == user_id)
        .order_by(models.Programme.name, models.Programme.id)
    ):
        result.entries += _discontinued_entries(programme)
        if not programme.is_active:
            continue
        entries, windows = _programme_entries(programme, now)
        result.entries += entries
        if not any(entry.on >= today and not entry.cancelled for entry in entries):
            result.undated.append(_undated_programme(programme, windows, today))


def _collect_listings(
    session: Session, user_id: uuid.UUID, now: datetime, result: CareerCalendar
) -> None:
    listing = models.Opportunity
    live = and_(listing.status == "active", listing.closed_at.is_(None))
    recent = listing.deadline >= now - timedelta(days=PAST_DAYS + 1)
    for opportunity in session.scalars(
        select(listing)
        .join(models.Bookmark, models.Bookmark.opportunity_id == listing.id)
        .options(joinedload(listing.company))
        .where(
            models.Bookmark.user_id == user_id,
            models.Bookmark.status.not_in(INACTIVE_BOOKMARKS),
            or_(recent, and_(live, listing.deadline.is_(None))),
        )
        .order_by(listing.deadline.asc().nulls_last(), listing.id)
        .limit(MAX_LISTINGS)
    ):
        company = opportunity.company.name if opportunity.company else None
        is_live = opportunity.status == "active" and opportunity.closed_at is None
        uid = _uid(opportunity.slug)
        if opportunity.deadline is None or opportunity.deadline_confidence != "explicit":
            passed = opportunity.deadline is not None and as_utc(opportunity.deadline) <= now
            if is_live and not passed:
                estimated = opportunity.deadline is not None
                result.undated.append(
                    Undated(
                        uid=uid,
                        kind="listing",
                        title=opportunity.title,
                        reason="estimate" if estimated else "no_deadline",
                        month=opportunity.deadline.strftime("%Y-%m") if estimated else None,
                        opportunity_slug=opportunity.slug,
                        context=company,
                    )
                )
            continue
        on, at, zone = _listing_date(opportunity)
        closed_early = opportunity.closed_at is not None and as_utc(opportunity.closed_at) < as_utc(
            opportunity.deadline
        )
        result.entries.append(
            Entry(
                uid=uid,
                kind="listing",
                title=opportunity.title,
                on=on,
                at=at,
                timezone=zone,
                cancelled=opportunity.status == "withdrawn" or closed_early,
                changed_at=opportunity.updated_at,
                opportunity_slug=opportunity.slug,
                context=company,
            )
        )


def _collect_tasks(session: Session, user_id: uuid.UUID, result: CareerCalendar) -> None:
    for item in session.scalars(
        select(models.PreparationItem)
        .options(joinedload(models.PreparationItem.programme))
        .where(
            models.PreparationItem.user_id == user_id,
            models.PreparationItem.due_on.is_not(None),
            models.PreparationItem.done_at.is_(None),
        )
        .order_by(models.PreparationItem.due_on, models.PreparationItem.id)
    ):
        result.entries.append(
            Entry(
                uid=_uid(f"task-{item.id}"),
                kind="task",
                title=item.title,
                on=item.due_on,
                changed_at=item.updated_at,
                programme_slug=item.programme.slug,
                edition_year=item.edition_year,
                task_id=item.id,
                context=item.programme.name,
            )
        )


def collect(session: Session, user_id: uuid.UUID, now: datetime) -> CareerCalendar:
    """Everything the reader follows, in three queries plus one for editions."""
    result = CareerCalendar()
    _collect_programmes(session, user_id, now, result)
    _collect_listings(session, user_id, now, result)
    _collect_tasks(session, user_id, result)
    today = now.astimezone(IST).date()
    first, last = today - timedelta(days=PAST_DAYS), today + timedelta(days=HORIZON_DAYS)
    unique = {entry.uid: entry for entry in result.entries if first <= entry.on <= last}
    result.entries = sorted(unique.values(), key=lambda entry: (entry.on, entry.title, entry.uid))
    return result


def is_past(entry: Entry, now: datetime) -> bool:
    return entry.at <= now if entry.at else entry.on < now.astimezone(IST).date()


def reminders_enabled(user: models.User | None) -> bool:
    """Opt-in: a missing value is no. Never use the opt-out helper for this one."""
    prefs = user.notification_prefs if user is not None else None
    return isinstance(prefs, dict) and prefs.get(REMINDER_PREFERENCE) is True


def reminder_entries(session: Session, user: models.User, now: datetime) -> list[Entry]:
    """Tasks due and watched programmes closing soon. Saved listings have their own email."""
    if not reminders_enabled(user):
        return []
    last = now.astimezone(IST).date() + timedelta(days=REMINDER_DAYS)
    return [
        entry
        for entry in collect(session, user.id, now).entries
        if entry.kind in {"task", "closes"}
        and not entry.cancelled
        and not is_past(entry, now)
        and entry.on <= last
    ]


# --- iCalendar -------------------------------------------------------------


def _escape(value: str) -> str:
    value = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return value.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: at most 75 octets a line, never splitting a character."""
    lines, current, octets = [], "", 0
    for character in line:
        size = len(character.encode())
        if octets + size > 75:
            lines.append(current)
            current, octets = " ", 1
        current += character
        octets += size
    return "\r\n".join([*lines, current])


def _stamp(value: datetime) -> str:
    return as_utc(value).strftime("%Y%m%dT%H%M%SZ")


SUMMARY = {"opens": "Opens", "closes": "Deadline", "listing": "Deadline", "task": "To do"}


def _event_lines(entry: Entry) -> list[str]:
    url = f"{get_settings().site_url.rstrip('/')}{entry.path}"
    summary = f"{SUMMARY[entry.kind]}: {entry.title}"
    if entry.context:
        summary += f" ({entry.context})"
    if entry.at is None:
        day = entry.on
        dates = [
            f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
            f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}",
        ]
    elif entry.kind == "opens":
        dates = [
            f"DTSTART:{_stamp(entry.at)}",
            f"DTEND:{_stamp(entry.at + timedelta(minutes=30))}",
        ]
    else:
        dates = [
            f"DTSTART:{_stamp(entry.at - timedelta(minutes=30))}",
            f"DTEND:{_stamp(entry.at)}",
        ]
    note = (
        "" if entry.at or entry.kind == "task" else "Check the exact time on the official page.\n"
    )
    changed = entry.changed_at or datetime(2026, 1, 1, tzinfo=UTC)
    return [
        "BEGIN:VEVENT",
        f"UID:{_escape(entry.uid)}",
        f"DTSTAMP:{_stamp(changed)}",
        f"LAST-MODIFIED:{_stamp(changed)}",
        *dates,
        f"SUMMARY:{_escape(summary)}",
        f"DESCRIPTION:{_escape(note + url)}",
        f"URL:{url}",
        *(["STATUS:CANCELLED"] if entry.cancelled else []),
        "TRANSP:TRANSPARENT",
        "END:VEVENT",
    ]


def build_feed(entries: list[Entry]) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Aspirova//Career calendar//EN",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:Aspirova career calendar",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    for entry in entries[:MAX_FEED_EVENTS]:
        lines += _event_lines(entry)
    return "\r\n".join(_fold(line) for line in [*lines, "END:VCALENDAR"]) + "\r\n"
