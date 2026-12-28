"""Devpost aggregator adapter using its public hackathon JSON API."""

import html
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic, sleep
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from core.adapters import NormalizedListing, RawListing
from core.destination_facts import public_host
from crawlers.common import (
    USER_AGENT,
    as_text,
    build_http_timeout,
    build_listings,
    content_hash,
    extract_text,
    is_plausible_deadline,
)
from crawlers.robots import RobotsCache

_API_URL = "https://devpost.com/api/hackathons"
_MAX_PAGES = 10
# The API's submission_period_dates carries only the deadline DAY, rendered in
# US Eastern time (an 11:45pm PST cutoff is listed under the next ET date).
# Each hackathon page states the exact cutoff, so read it there; otherwise
# keep the end of the stated Eastern day so a listing never closes early.
_DEVPOST_ZONE = ZoneInfo("America/New_York")
_PAGE_INTERVAL_SECONDS = 1.0
_MAX_DEADLINE_PAGES = 120

HealthStatus = Literal["ok", "degraded", "broken"]


class DevpostAdapter:
    """SourceAdapter for Devpost's multi-organizer hackathon feed."""

    source_slug = "devpost"
    requires_browser = False

    def __init__(
        self,
        timeout: float = 15.0,
        *,
        deadline_pages: bool = True,
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        self._client = httpx.Client(
            timeout=build_http_timeout(timeout),
            headers={"User-Agent": USER_AGENT},
        )
        self._last_health: HealthStatus = "ok"
        self._expected_total: int | None = None
        self._deadline_pages = deadline_pages
        self._sleep = sleeper
        self._robots = RobotsCache(lambda url: self._client.get(url))
        self._last_page_request: float | None = None
        self._deadline_counts: dict[str, int] = {}

    def fetch(self) -> list[RawListing]:
        listings: list[RawListing] = []
        degraded = False
        self._expected_total = None
        self._deadline_counts = {"exact": 0, "day_only": 0}

        for page in range(1, _MAX_PAGES + 1):
            try:
                response = self._client.get(
                    _API_URL,
                    params={"status[]": "open", "page": page},
                )
            except httpx.RequestError:
                self._last_health = "degraded"
                return listings

            if response.status_code == 404:
                self._last_health = "broken"
                return listings
            if response.status_code != 200:
                self._last_health = "degraded"
                return listings

            try:
                payload = response.json()
            except ValueError:
                self._last_health = "degraded"
                return listings

            if not isinstance(payload, dict):
                self._last_health = "degraded"
                return listings

            declared_total = _declared_total(payload)
            if declared_total is not None:
                self._expected_total = declared_total

            hackathons = payload.get("hackathons")
            if not isinstance(hackathons, list):
                self._last_health = "degraded"
                return listings
            if not hackathons:
                self._last_health = "degraded" if degraded else "ok"
                return listings

            def build_hackathon(hackathon: Any) -> RawListing:
                if not isinstance(hackathon, dict):
                    raise TypeError("hackathon is not an object")

                hackathon_id = hackathon.get("id")
                source_url = as_text(hackathon.get("url"))
                if hackathon_id is None or not source_url:
                    raise KeyError("id/url")

                return RawListing(
                    source_slug=self.source_slug,
                    external_id=str(hackathon_id),
                    source_url=source_url,
                    content_hash=content_hash(hackathon),
                    raw_payload=hackathon,
                )

            for hackathon in hackathons:
                self._attach_official_deadline(hackathon)

            page_listings = build_listings(
                hackathons,
                build_hackathon,
                source_slug=self.source_slug,
            )
            if len(page_listings) != len(hackathons):
                degraded = True
            listings.extend(page_listings)

        self._last_health = "degraded" if degraded else "ok"
        return listings

    def _attach_official_deadline(self, hackathon: Any) -> None:
        """Copy the page's exact cutoff into the payload, so it is part of the hash."""
        if not isinstance(hackathon, dict):
            return
        url = as_text(hackathon.get("url"))
        official = None
        if (
            self._deadline_pages
            and _is_devpost_page(url)
            and sum(self._deadline_counts.values()) < _MAX_DEADLINE_PAGES
        ):
            official = self._official_deadline(url)
        if official is None:
            self._deadline_counts["day_only"] = self._deadline_counts.get("day_only", 0) + 1
            return
        self._deadline_counts["exact"] = self._deadline_counts.get("exact", 0) + 1
        hackathon["official_deadline_iso"], hackathon["official_deadline_text"] = official

    def _official_deadline(self, url: str) -> tuple[str, str] | None:
        try:
            if not self._robots.allowed(url):
                return None
            if self._last_page_request is not None:
                remaining = _PAGE_INTERVAL_SECONDS - (monotonic() - self._last_page_request)
                if remaining > 0:
                    self._sleep(remaining)
            self._last_page_request = monotonic()
            response = self._client.get(url)
        except httpx.RequestError:
            return None
        if response.status_code != 200:
            return None
        return official_deadline_from_page(response.text)

    def parse(self, raw: RawListing) -> NormalizedListing:
        hackathon = raw.raw_payload
        organizer = extract_text(as_text(hackathon.get("organization_name"))) or None

        displayed_location = hackathon.get("displayed_location") or {}
        if not isinstance(displayed_location, dict):
            displayed_location = {}
        location = extract_text(as_text(displayed_location.get("location"))) or None

        themes: list[str] = []
        raw_themes = hackathon.get("themes") or []
        if isinstance(raw_themes, list):
            for theme in raw_themes:
                if not isinstance(theme, dict):
                    continue
                name = extract_text(as_text(theme.get("name")))
                if name:
                    themes.append(name)

        description_parts = [extract_text(as_text(hackathon.get("description")))]
        description_parts.extend(themes)
        description_raw = " ".join(part for part in description_parts if part)

        dates = as_text(hackathon.get("submission_period_dates")) or None
        deadline, precision = _deadline(hackathon, dates)
        apply_url = as_text(hackathon.get("url")) or raw.source_url

        return NormalizedListing(
            source_slug=self.source_slug,
            external_id=raw.external_id,
            source_url=raw.source_url,
            title=extract_text(as_text(hackathon.get("title"))),
            company_name=organizer or "Devpost",
            company_domain=None,
            location=location,
            is_remote="online" in (location or "").lower(),
            category="hackathon",
            description_raw=description_raw,
            apply_url=apply_url,
            deadline=deadline,
            meta={
                "platform": "devpost",
                "organizer": organizer,
                "prize": _strip_html(hackathon.get("prize_amount")),
                "themes": themes,
                "registrations_count": hackathon.get("registrations_count"),
                "mode": location,
                "dates": dates,
                "deadline_precision": precision,
                "deadline_timezone": "America/New_York" if precision == "day" else None,
                "deadline_source_text": (
                    as_text(hackathon.get("official_deadline_text")) or None
                    if precision == "minute"
                    else dates
                ),
            },
            deadline_confidence="explicit" if deadline is not None else "unknown",
        )

    def health(self) -> HealthStatus:
        return self._last_health

    def coverage(self) -> dict[str, Any]:
        return {
            "mode": "declared_total" if self._expected_total is not None else "unknown",
            "expected_total": self._expected_total,
            "note": None if self._expected_total is not None else "source declares no total",
            "details": {"deadline_pages": dict(self._deadline_counts)},
        }


def _is_devpost_page(url: str) -> bool:
    return url.startswith("https://") and (public_host(url) or "").endswith(".devpost.com")


def official_deadline_from_page(page: str) -> tuple[str, str] | None:
    """Return the page's ISO cutoff and its own wording, e.g. '... @ 6:00pm PST'."""
    soup = BeautifulSoup(page, "html.parser")
    tag = soup.select_one("div.deadline[data-iso-date]") or soup.select_one(
        "[data-date-info-tag][data-iso-date]"
    )
    if tag is None:
        return None
    iso = as_text(tag.get("data-iso-date"))
    text = " ".join(tag.get_text(" ", strip=True).split())
    return (iso, text) if iso else None


def _stated_deadline_day(value: Any) -> date | None:
    text = as_text(value)
    if not text:
        return None
    # Ranges omit the year from the start date; the final segment is the
    # submission deadline and always carries the year. Same-month ranges also
    # omit its month ("Dec 10 - 18, 2026"), so borrow the start's month.
    segments = re.split(r"\s+[-\u2013\u2014]\s+", text)
    deadline_text = segments[-1].strip()
    month = re.match(r"([A-Za-z]{3})\s", segments[0].strip())
    if re.fullmatch(r"\d{1,2}, \d{4}", deadline_text) and len(segments) > 1 and month:
        deadline_text = f"{month[1]} {deadline_text}"
    try:
        return datetime.strptime(deadline_text, "%b %d, %Y").date()
    except ValueError:
        return None


def _parse_submission_deadline(value: Any) -> datetime | None:
    """End of the stated deadline day in US Eastern time, as a UTC instant."""
    day = _stated_deadline_day(value)
    if day is None:
        return None
    parsed = datetime.combine(day, time(23, 59, 59), _DEVPOST_ZONE).astimezone(UTC)
    return parsed if is_plausible_deadline(parsed) else None


def _deadline(hackathon: dict, dates: str | None) -> tuple[datetime | None, str | None]:
    """Prefer the page's exact cutoff when it agrees with the API's stated day."""
    day = _stated_deadline_day(dates)
    iso = as_text(hackathon.get("official_deadline_iso"))
    if iso:
        try:
            exact = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except ValueError:
            exact = None
        if (
            exact is not None
            and exact.tzinfo is not None
            and (day is None or abs(exact.astimezone(_DEVPOST_ZONE).date() - day) <= timedelta(1))
            and is_plausible_deadline(exact)
        ):
            return exact.astimezone(UTC), "minute"
    fallback = _parse_submission_deadline(dates)
    return fallback, "day" if fallback is not None else None


def _strip_html(value: Any) -> str:
    text = as_text(value)
    if not text:
        return ""
    return BeautifulSoup(html.unescape(text), "html.parser").get_text(strip=True)


def _declared_total(payload: Any) -> int | None:
    if not isinstance(payload, dict):
        return None
    containers = [payload]
    meta = payload.get("meta")
    if isinstance(meta, dict):
        containers.append(meta)

    for container in containers:
        for key in ("total", "total_count", "totalCount"):
            value = container.get(key)
            if value is None:
                continue
            try:
                return max(int(value), 0)
            except (TypeError, ValueError):
                return None
    return None
