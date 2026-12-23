"""One reader's dates: watched programmes, saved listings and their own tasks (N02).

The page, the private feed and the reminders all read ``collect`` so they cannot
disagree. Programme windows come from ``programme_state``, the same snapshot the
watch notices use. A date is only ever placed on a day when its source states one.
"""

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import quote

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from core import models
from core.config import get_settings
from core.hiring_calendar import IST, calendar_zone
from core.programme_requirements import source_tasks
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
_ICAL_CONTROLS = dict.fromkeys([*range(9), 11, 12, *range(14, 32), 127])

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
    source_key: str | None = None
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


def tables_ready(session: Session) -> bool:
    # The migration creates both tables in the same transaction.
    return session.scalar(select(func.to_regclass("calendar_feeds").is_not(None))) is True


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
    entries = []
    windows = programme_state(programme, now=now, include_cancelled=True)["windows"]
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
            entry = Entry(
                uid=_uid(name if kind == "closes" else f"{name}-opens"),
                kind=kind,
                title=programme.name,
                on=on,
                at=at,
                timezone=zone,
                changed_at=changed.get(window["year"]),
                programme_slug=programme.slug,
                edition_year=window["year"],
                calendar_item=f"{programme.slug}:{window['key']}",
                context=_organiser(programme),
            )
            withdrawn = window["stored_status"] == "discontinued" or not programme.is_active
            # Only while the cutoff is still ahead. The daily refresh also stores "closed"
            # once a cutoff passes, even when the page could not be checked again.
            closed_early = (
                kind == "closes" and window["status"] == "closed" and not is_past(entry, now)
            )
            if withdrawn or closed_early:
                stamp = entry.changed_at or programme.updated_at
                if withdrawn:
                    stamp = max(stamp, programme.updated_at)
                entry = replace(entry, cancelled=True, changed_at=stamp)
            entries.append(entry)
    return entries, windows


def _undated_programme(programme: models.Programme, windows: list[dict], today: date) -> Undated:
    """The one honest line for a watched programme without a confirmed date ahead."""
    reason, month = "not_announced", None
    this_month = today.isoformat()[:7]
    for window in windows:
        if window["status"] == "open" and window.get("rolling"):
            reason, month = "rolling", None
            break
        months = sorted(
            window[f"{kind}_at"][:7]
            for kind in ("opens", "closes")
            if window[f"{kind}_at"]
            and window[f"{kind}_at"][:7] >= this_month
            and (window["basis"] != "official" or window[f"{kind}_precision"] == "month")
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
    for programme in session.scalars(
        select(models.Programme)
        .join(models.ProgrammeWatch, models.ProgrammeWatch.programme_id == models.Programme.id)
        .options(selectinload(models.Programme.editions))
        .where(models.ProgrammeWatch.user_id == user_id)
        .order_by(models.Programme.name, models.Programme.id)
    ):
        entries, windows = _programme_entries(programme, now)
        result.entries += entries
        if not programme.is_active:
            continue
        if not any(not is_past(entry, now) and not entry.cancelled for entry in entries):
            active_windows = [
                window
                for window in windows
                if window["stored_status"] != "discontinued" and window["status"] != "closed"
            ]
            if active_windows or not windows:
                result.undated.append(
                    _undated_programme(programme, active_windows, now.astimezone(IST).date())
                )


def _collect_listings(
    session: Session, user_id: uuid.UUID, now: datetime, result: CareerCalendar
) -> None:
    listing = models.Opportunity
    live = and_(listing.status == "active", listing.closed_at.is_(None))
    stated = listing.deadline_confidence == "explicit"
    recent = and_(stated, listing.deadline >= now - timedelta(days=PAST_DAYS + 1))
    undated = or_(
        listing.deadline.is_(None), listing.deadline_confidence.is_distinct_from("explicit")
    )
    for opportunity in session.scalars(
        select(listing)
        .join(models.Bookmark, models.Bookmark.opportunity_id == listing.id)
        .options(joinedload(listing.company))
        .where(
            models.Bookmark.user_id == user_id,
            models.Bookmark.status.not_in(INACTIVE_BOOKMARKS),
            or_(recent, and_(live, undated)),
        )
        .order_by(case((stated, listing.deadline)).asc().nulls_last(), listing.id)
        .limit(MAX_LISTINGS)
    ):
        company = opportunity.company.name if opportunity.company else None
        is_live = opportunity.status == "active" and opportunity.closed_at is None
        uid = _uid(opportunity.slug)
        if opportunity.deadline is None or opportunity.deadline_confidence != "explicit":
            passed = opportunity.deadline is not None and as_utc(opportunity.deadline) <= now
            if is_live:
                estimated = opportunity.deadline is not None
                month = opportunity.deadline.strftime("%Y-%m") if estimated and not passed else None
                result.undated.append(
                    Undated(
                        uid=uid,
                        kind="listing",
                        title=opportunity.title,
                        reason="estimate" if estimated else "no_deadline",
                        month=month,
                        opportunity_slug=opportunity.slug,
                        context=company,
                    )
                )
            continue
        on, at, zone = _listing_date(opportunity)
        closed = as_utc(opportunity.closed_at) if opportunity.closed_at is not None else None
        closed_early = closed is not None and (
            closed < at if at else closed.astimezone(calendar_zone(zone)).date() < on
        )
        changed_at = max(opportunity.updated_at, closed) if closed else opportunity.updated_at
        result.entries.append(
            Entry(
                uid=uid,
                kind="listing",
                title=opportunity.title,
                on=on,
                at=at,
                timezone=zone,
                cancelled=opportunity.status == "withdrawn" or closed_early,
                changed_at=changed_at,
                opportunity_slug=opportunity.slug,
                context=company,
            )
        )


def _collect_tasks(session: Session, user_id: uuid.UUID, result: CareerCalendar) -> None:
    labels: dict[tuple[int, int], dict[str, str]] = {}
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
        title = item.title
        if item.source_key is not None and item.programme.is_active:
            edition = (item.programme_id, item.edition_year)
            if edition not in labels:
                labels[edition] = {
                    task.key: task.label for task in source_tasks(item.programme, item.edition_year)
                }
            title = labels[edition].get(item.source_key, title)
        result.entries.append(
            Entry(
                uid=_uid(f"task-{item.id}"),
                kind="task",
                title=title,
                on=item.due_on,
                changed_at=item.updated_at,
                programme_slug=item.programme.slug,
                edition_year=item.edition_year,
                task_id=item.id,
                source_key=item.source_key,
                context=item.programme.name,
            )
        )


def collect(session: Session, user_id: uuid.UUID, now: datetime) -> CareerCalendar:
    """Everything the reader follows, in three queries plus one for editions."""
    result = CareerCalendar()
    _collect_programmes(session, user_id, now, result)
    _collect_listings(session, user_id, now, result)
    _collect_tasks(session, user_id, result)
    unique = {
        entry.uid: entry
        for entry in result.entries
        if -PAST_DAYS <= (entry.on - _local_day(entry, now)).days <= HORIZON_DAYS
    }
    result.entries = sorted(unique.values(), key=lambda entry: (entry.on, entry.title, entry.uid))
    return result


def is_past(entry: Entry, now: datetime) -> bool:
    return entry.at <= now if entry.at else entry.on < _local_day(entry, now)


def _local_day(entry: Entry, now: datetime) -> date:
    return now.astimezone(calendar_zone(entry.timezone)).date()


def reminders_enabled(user: models.User | None) -> bool:
    """Opt-in: a missing value is no. Never use the opt-out helper for this one."""
    prefs = user.notification_prefs if user is not None else None
    return isinstance(prefs, dict) and prefs.get(REMINDER_PREFERENCE) is True


def reminder_entries(session: Session, user: models.User, now: datetime) -> list[Entry]:
    """Tasks due and watched programmes closing soon. Saved listings have their own email."""
    if not reminders_enabled(user):
        return []
    calendar = CareerCalendar()
    _collect_programmes(session, user.id, now, calendar)
    _collect_tasks(session, user.id, calendar)
    return [
        entry
        for entry in calendar.entries
        if entry.kind in {"task", "closes"}
        and not entry.cancelled
        and not is_past(entry, now)
        and entry.on <= _local_day(entry, now) + timedelta(days=REMINDER_DAYS)
    ]


# --- iCalendar -------------------------------------------------------------


def _escape(value: str) -> str:
    value = value.translate(_ICAL_CONTROLS)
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
    context = f" ({entry.context})" if entry.context else ""
    summary = f"{SUMMARY[entry.kind]}: {entry.title}{context}"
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
