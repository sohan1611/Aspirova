"""Deterministic calendar source parsing and recurrence rules, without DB changes."""

import calendar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
import json
from pathlib import Path
import re
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

IST = timezone(timedelta(hours=5, minutes=30))
IST_NAME = "Asia/Kolkata"
DeadlinePrecision = Literal["minute", "day", "month", "unknown"]
DEADLINE_FIELDS = ("closes_at", "closes_precision", "closes_timezone", "closes_source_text")
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
SOURCE = json.loads((DATA_DIR / "hiring_calendar_2027.json").read_text(encoding="utf-8"))
METADATA = json.loads((DATA_DIR / "hiring_calendar_metadata.json").read_text(encoding="utf-8"))
CALENDAR_META = METADATA["programmes"]
SLUG_BY_ROW_ID = {meta["row_id"]: slug for slug, meta in CALENDAR_META.items()}
ROWS = {row["id"]: row for row in SOURCE["opportunities"]}
META_BY_NAME = {
    (ROWS[meta["row_id"]]["opportunity"].casefold(), meta["organiser"].casefold()): meta
    for meta in CALENDAR_META.values()
    if meta["row_id"] in ROWS
}
META_BY_NAME.update(
    {
        (meta["name"].casefold(), meta["organiser"].casefold()): meta
        for meta in CALENDAR_META.values()
    }
)
MONTHS = {name.lower(): number for number, name in enumerate(calendar.month_abbr) if name}
MONTHS.update({name.lower(): number for number, name in enumerate(calendar.month_name) if name})
MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
CALENDAR_DAY_PATTERN = (
    rf"(?:\d{{1,2}}\s+(?:{MONTH_PATTERN})\s+\d{{4}}|"
    rf"(?:{MONTH_PATTERN})\s+\d{{1,2}},?\s+\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}})"
)
DEADLINE_ZONES = {
    "IST": IST_NAME,
    "PT": "America/Los_Angeles",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "ET": "America/New_York",
    "EST": "America/New_York",
    "EDT": "America/New_York",
    "CST": "America/Chicago",
    "CDT": "America/Chicago",
    "CET": "Europe/Berlin",
    "CEST": "Europe/Berlin",
    "GMT": "Europe/London",
    "BST": "Europe/London",
    "UTC": "UTC",
    "AOE": "Etc/GMT+12",
    "JST": "Asia/Tokyo",
    "GENEVA TIME": "Europe/Zurich",
}
_CLOCK_PATTERN = r"(?:midnight|\d{1,2}(?::\d{2})?\s*[ap]m|\d{1,2}:\d{2})"
_ZONE_ALIASES = "|".join(re.escape(zone) for zone in DEADLINE_ZONES)
_ZONE_PATTERN = rf"(?:{_ZONE_ALIASES}|[a-z_]+(?:/[a-z0-9_+\-]+)+)\b"
_ZONE_PREFIX = r"(?:\(\s*(?:official,\s*)?)?"
_DATE_SUFFIX = (
    rf"(?:[,\s]+\(?(?:at\s+)?(?P<clock>{_CLOCK_PATTERN})(?![\w:])"
    rf"(?:\s*{_ZONE_PREFIX}(?P<clock_zone>{_ZONE_PATTERN})\)?)?\)?"
    rf"|[,\s]+(?:in\s+)?{_ZONE_PREFIX}(?P<day_zone>{_ZONE_PATTERN})\)?)"
)
CALENDAR_DAY_RE = re.compile(rf"(?P<date>{CALENDAR_DAY_PATTERN})\b(?:{_DATE_SUFFIX})?", re.I)
OFFICIAL_RECURRENCE_BASES = {
    "official",
    "official annual rule",
    "official monthly rule",
    "official standing rule",
    "official standing annual recruitment pattern",
}
ROLLING_KINDS = {
    "vacancy_based",
    "lab_dependent",
    "nomination_based",
    "paused",
    "always_open",
    "annual_cycle",
}


def calendar_metadata(slug: str, name: str, organiser: str) -> dict:
    meta = CALENDAR_META.get(slug, META_BY_NAME.get((name.casefold(), organiser.casefold()), {}))
    return meta if meta.get("row_id") in ROWS else {}


def recurrence_is_official(meta: dict) -> bool:
    """An explicit rule basis takes precedence over the source row's date basis."""
    basis = meta.get("recurrence", {}).get(
        "basis", meta.get("date_basis", ROWS.get(meta.get("row_id"), {}).get("date_basis", ""))
    )
    return " ".join(basis.casefold().split()) in OFFICIAL_RECURRENCE_BASES


@dataclass(frozen=True)
class ParsedDate:
    start: datetime | None = None
    end: datetime | None = None
    precision: DeadlinePrecision | None = None
    note: str | None = None
    timezone: str | None = None
    source_text: str | None = None


def at_day(value: date, *, end: bool = False, zone: tzinfo = IST) -> datetime:
    return datetime.combine(value, time.max if end else time.min, zone)


def calendar_zone(zone: str | None) -> tzinfo:
    """None means the source states no zone; its days then sit on the calendar's IST axis."""
    return ZoneInfo(zone) if zone else IST


def calendar_closing_boundary(closing: datetime | None, zone: str | None) -> datetime | None:
    """Place the official closing day on the calendar's IST date axis."""
    if closing is None or zone is None:
        return closing
    return at_day(closing.astimezone(calendar_zone(zone)).date(), end=True)


def calendar_opening_boundary(opening: datetime | None, zone: str | None) -> datetime | None:
    if opening is None or zone is None:
        return opening
    return at_day(opening.astimezone(calendar_zone(zone)).date())


def month_date(year: int, month: int, *, end: bool = False) -> datetime:
    day = calendar.monthrange(year, month)[1] if end else 1
    return at_day(date(year, month, day), end=end)


def _calendar_day(text: str) -> date:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    first, second, year = text.replace(",", "").split()
    day, month = (first, second) if first.isdigit() else (second, first)
    return date(int(year), MONTHS[month.lower()], int(day))


def _zoned_time(value: date, clock: str, zone: ZoneInfo, label: str) -> datetime:
    if clock.casefold() == "midnight":
        wall_time = time.min
    else:
        match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([ap]m)?", clock.lower())
        hour, minute = int(match[1]), int(match[2] or 0)
        if match[3]:
            if not 1 <= hour <= 12:
                raise ValueError("Invalid 12-hour time")
            hour = hour % 12 + (12 if match[3] == "pm" else 0)
        wall_time = time(hour, minute)
    local = datetime.combine(value, wall_time, zone)
    # Round-trip through UTC to reject a skipped hour. During a repeated hour,
    # a specific abbreviation can distinguish the two possible instants.
    instants = {}
    for fold in (0, 1):
        instant = local.replace(fold=fold).astimezone(UTC)
        round_trip = instant.astimezone(zone)
        if round_trip.replace(tzinfo=None) == local.replace(tzinfo=None):
            instants[instant] = round_trip.tzname()
    if len(instants) == 1:
        return next(iter(instants))
    matching = [instant for instant, name in instants.items() if name == label.upper()]
    if len(matching) == 1:
        return matching[0]
    raise ValueError("Deadline time is ambiguous or does not exist")


def parse_calendar_date(text: str, *, year: int = 2027) -> ParsedDate:
    """Keep the source wording while distinguishing local days from exact instants."""
    clean = text.strip().replace("–", "-").replace("—", "-")
    expected = bool(re.search(r"\b(?:expected|tentative)\b", clean, re.I))
    clean = re.sub(r"^(?:expected|tentative)\s*(?:(?:in|by|on)\b\s*|:\s*)?", "", clean, flags=re.I)
    clean = re.sub(r"^(listed by|open by|live by|early|late|mid)\s+", "", clean, flags=re.I)
    day_match = CALENDAR_DAY_RE.match(clean)
    annotations = clean[day_match.end() :] if day_match else ""
    try:
        if (
            day_match
            and re.fullmatch(r"(?:\s*\([^)]*\))*\s*", annotations)
            and not re.search(rf"\b{_CLOCK_PATTERN}\b", annotations, re.I)
        ):
            value = _calendar_day(day_match["date"])
            if expected:
                return ParsedDate(
                    month_date(value.year, value.month),
                    month_date(value.year, value.month, end=True),
                    "month",
                    source_text=text,
                )
            label = day_match["clock_zone"] or day_match["day_zone"]
            zone_name = DEADLINE_ZONES.get(label.upper(), label) if label else None
            if day_match["clock"]:
                if not label:
                    raise ValueError("Deadline time has no timezone")
                instant = _zoned_time(value, day_match["clock"], ZoneInfo(zone_name), label)
                return ParsedDate(instant, instant, "minute", timezone=zone_name, source_text=text)
            zone = ZoneInfo(zone_name) if label else IST
            return ParsedDate(
                at_day(value, zone=zone),
                at_day(value, end=True, zone=zone),
                "day",
                timezone=zone_name,
                source_text=text,
            )
        clean = re.sub(r"\([^)]*\)", "", clean).strip()
        months_match = re.fullmatch(
            rf"({MONTH_PATTERN})(?:\s*-\s*({MONTH_PATTERN}))?(?:\s+(\d{{4}}))?",
            clean,
            re.I,
        )
        if months_match:
            first = MONTHS[months_match[1].lower()]
            last = MONTHS[(months_match[2] or months_match[1]).lower()]
            start_year = int(months_match[3] or year)
            end_year = start_year + (last < first)
            return ParsedDate(
                month_date(start_year, first),
                month_date(end_year, last, end=True),
                "month",
                source_text=text,
            )
    except (OverflowError, ValueError, ZoneInfoNotFoundError):
        pass
    return ParsedDate(note=f"No fixed date parsed in {text}", source_text=text)


def source_status(row: dict, override: dict) -> str:
    if "status" in override:
        return override["status"]
    status = row["status_as_of_2026_11_13"]
    if status == "Confirmed Open":
        return "open"
    if status == "Closed — Next Cycle Watch":
        return "closed"
    if status in {"Announced — Upcoming", "Confirmed Annual Window"}:
        return "announced"
    if row["date_basis"] == "Official 2027 Published":
        return "announced"
    return "expected"


def source_window(slug: str) -> dict:
    meta = CALENDAR_META[slug]
    row = ROWS[meta["row_id"]]
    override = METADATA["overrides"].get(row["id"], {})
    status = source_status(row, override)
    opening = parse_calendar_date(row["application_open"])
    closing = parse_calendar_date(row["registration_deadline"])
    opens_precision, closes_precision = opening.precision, closing.precision
    opens_at, closes_at = opening.start, closing.end
    closes_timezone = closing.timezone
    notes = [value.note for value in (opening, closing) if value.note]
    if status == "expected":
        opens_at = month_date(opens_at.year, opens_at.month) if opens_at else None
        if closes_at:
            local_closing = closes_at.astimezone(calendar_zone(closes_timezone))
            closes_at = month_date(local_closing.year, local_closing.month, end=True)
            closes_timezone = None
    if "opens_at" in override:
        opens_at = override["opens_at"]
    exact_cutoff = closes_precision == "minute" and status != "expected"
    deadline_rolling = bool(
        opens_at and not exact_cutoff and (meta.get("deadline_rolling") or closes_at is None)
    )
    if deadline_rolling:
        local_opening = (opening.end or opens_at).astimezone(IST)
        closes_at = month_date(local_opening.year, local_opening.month, end=True)
        closes_timezone = None
        notes.append("calendar_deadline_rolling")
    recurrence = meta.get("recurrence")
    if recurrence:
        occurrences = recurrence_windows(meta["cycle_year"], recurrence)
        opens_at = min(item[0] for item in occurrences)
        closes_at = max(item[1] for item in occurrences)
        status = "announced" if recurrence_is_official(meta) else "expected"
        opens_precision = closes_precision = (
            recurrence["precision"] if status == "announced" else "month"
        )
        closes_timezone = None
    elif exact_cutoff:
        notes.append("calendar_exact_closes_at")
    rolling = opens_at is None and closes_at is None
    if override.get("reason"):
        notes.append(override["reason"])
    return {
        "status": status,
        "opens_at": opens_at,
        "closes_at": closes_at,
        "opens_precision": ("month" if status == "expected" and opens_at else opens_precision),
        "closes_precision": (
            "month"
            if closes_at and (status == "expected" or deadline_rolling)
            else closes_precision or "unknown"
        ),
        "opens_timezone": (opening.timezone if not recurrence and status != "expected" else None),
        "closes_timezone": closes_timezone,
        "closes_source_text": closing.source_text,
        "rolling": rolling,
        "deadline_rolling": deadline_rolling,
        "notes": "\n".join([row["verification_note"], *notes]).strip(),
    }


def has_rolling_deadline(meta: dict, notes: str | None) -> bool:
    return bool(meta.get("deadline_rolling") and "calendar_exact_closes_at" not in (notes or ""))


def legacy_boundary_precision(
    field: str,
    value: datetime | None,
    *,
    status: str,
    notes: str | None,
    source: dict,
    rule: dict | None,
    official_rule: bool,
) -> DeadlinePrecision | None:
    if value is None:
        return None
    if status == "expected":
        return "month"
    if official_rule and rule:
        return rule["precision"]
    if f"calendar_exact_{field}" in (notes or ""):
        return "day"
    precision = rule["precision"] if rule else source.get(field.replace("_at", "_precision"))
    return "month" if precision == "month" else "day"


def hard_closing(
    closing: datetime | None, stored_precision: DeadlinePrecision | None
) -> datetime | None:
    return None if stored_precision in {"month", "unknown"} else closing


def recurrence_windows(year: int, rule: dict) -> list[tuple[datetime, datetime]]:
    result = []
    for window in rule["windows"]:
        open_year = year + window.get("open_year_offset", 0)
        close_year = year + window.get("close_year_offset", 0)
        if not 1 <= open_year <= 9999 or not 1 <= close_year <= 9999:
            continue
        opening = at_day(date(open_year, window["open_month"], window.get("open_day", 1)))
        closing = at_day(
            date(
                close_year,
                window["close_month"],
                window.get("close_day", calendar.monthrange(close_year, window["close_month"])[1]),
            ),
            end=True,
        )
        result.append((opening, closing))
    return result


def official_status(
    status: str, opens_at: datetime | None, closes_at: datetime | None, now: datetime
) -> str:
    if status not in {"announced", "open"}:
        return status
    if closes_at is not None and now > closes_at:
        return "closed"
    if opens_at is not None and now < opens_at:
        return "announced"
    if opens_at is not None and opens_at <= now:
        return "open"
    return status


def projection_needed(
    year: int,
    status: str,
    opening: datetime | None,
    closing: datetime | None,
    now: datetime,
    *,
    closes_timezone: str | None = None,
) -> bool:
    """Include expired tentative windows and preceding-year intake applications."""
    boundary = closing or opening
    last_visible_day = calendar_closing_boundary(closing, closes_timezone)
    if closing is not None and last_visible_day is not None:
        # A cutoff can still be hours away when its official day leaves the calendar.
        boundary = min(closing, last_visible_day)
    return status == "closed" or year < now.year or bool(boundary and boundary < now)


def projected_boundaries(
    opening: datetime | None, closing: datetime | None, closes_timezone: str | None = None
) -> tuple[datetime | None, datetime | None]:
    opening = shift_year(opening.astimezone(IST)) if opening else None
    closing_zone = calendar_zone(closes_timezone)
    closing = shift_year(closing.astimezone(closing_zone)) if closing else None
    return (
        month_date(opening.year, opening.month) if opening else None,
        month_date(closing.year, closing.month, end=True) if closing else None,
    )


def shift_year(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(
        year=value.year + 1, day=min(value.day, calendar.monthrange(value.year + 1, value.month)[1])
    )


def category_for(row: dict) -> str:
    if row["category"] in {
        "open_source",
        "early_career",
        "government_exam",
        "research_internship",
        "government_internship",
        "international_research",
        "corporate_research",
        "recurring_competition",
        "scholarship",
        "fellowship",
        "conference",
    }:
        return row["category"]
    if row["category"] == "Govt":
        return "government_internship"
    if row["category"] == "Competition":
        return "recurring_competition"
    if row["category"] == "Tech":
        return "early_career"
    return (
        "research_internship" if row["geography"].startswith("India") else "international_research"
    )
