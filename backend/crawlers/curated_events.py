"""Organiser-run events that we add by hand after checking the official page.

Some events live only on the organiser's own site, on no platform we crawl.
``data/curated_events.json`` lists them and says how to add one; organisers
cannot post here.

Every crawl reads each event's page again before returning it. A sighting
refreshes ``last_seen_at``, which readers see as "Seen open at its source", so
it has to rest on a real check and not on our own file. A failed check returns
nothing for that event and closes nothing: this source is not in
``FULL_INVENTORY_SOURCES``, and the listing still closes at its own deadline.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from typing import Any, Literal

from core.adapters import NormalizedListing, RawListing
from core.public_http import public_client
from crawlers.common import (
    USER_AGENT,
    build_http_timeout,
    content_hash,
    iso_or_none,
    parse_iso_datetime,
    request_with_retries,
)
from crawlers.robots import RobotsCache
from crawlers.watchdog import beat as watchdog_beat

DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "curated_events.json"
_MAX_RETRIES = 2

HealthStatus = Literal["ok", "degraded", "broken"]


def load_events(path: Path = DATA_PATH) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["events"]


class CuratedEventsAdapter:
    """SourceAdapter for the reviewed events in data/curated_events.json."""

    source_slug = "curated_events"
    requires_browser = False

    def __init__(
        self,
        timeout: float = 15.0,
        *,
        path: Path = DATA_PATH,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        self._client = public_client(
            timeout=build_http_timeout(timeout),
            headers={"User-Agent": USER_AGENT},
        )
        self._path = path
        self._now = now
        self._sleep = sleeper
        self._robots = RobotsCache(lambda url: self._client.get(url))
        self._last_health: HealthStatus = "ok"
        self._open_count = 0
        self._failed_checks: dict[str, str] = {}

    def fetch(self) -> list[RawListing]:
        # Closed listings are deleted after a grace period, so returning an event
        # whose registration has closed would create it again.
        now = self._now()
        open_events = [
            event
            for event in load_events(self._path)
            if datetime.fromisoformat(event["registration_closes_at"]) > now
        ]
        self._open_count = len(open_events)
        self._failed_checks = {}

        listings: list[RawListing] = []
        for event in open_events:
            reason = self._failed_check(event)
            watchdog_beat(f"curated_events:{event['external_id']}")
            if reason is not None:
                self._failed_checks[event["external_id"]] = reason
                continue
            listings.append(
                RawListing(
                    source_slug=self.source_slug,
                    external_id=event["external_id"],
                    source_url=event["page_url"],
                    content_hash=content_hash(event),
                    raw_payload=event,
                )
            )

        self._last_health = "degraded" if self._failed_checks else "ok"
        return listings

    def parse(self, raw: RawListing) -> NormalizedListing:
        event = raw.raw_payload
        return NormalizedListing(
            source_slug=self.source_slug,
            external_id=raw.external_id,
            source_url=raw.source_url,
            title=event["title"],
            company_name=event["organiser"],
            company_domain=event["organiser_domain"],
            location="Online" if event["is_online"] else None,
            is_remote=event["is_online"],
            category=event["category"],
            description_raw=event["description"],
            apply_url=event["apply_url"],
            posted_at=None,
            deadline=parse_iso_datetime(event["registration_closes_at"]),
            deadline_confidence="explicit",
            meta={
                "platform": "curated_events",
                "is_online": event["is_online"],
                "is_paid": event["is_paid"],
                "team_min": event["team_min"],
                "team_size": event["team_size"],
                "eligibility": event["eligibility"],
                "prizes": event["prizes"],
                "starts_at": iso_or_none(parse_iso_datetime(event["starts_at"])),
                "ends_at": iso_or_none(parse_iso_datetime(event["ends_at"])),
            },
        )

    def health(self) -> HealthStatus:
        return self._last_health

    def coverage(self) -> dict[str, Any]:
        if self._failed_checks:
            reasons = ", ".join(f"{key}: {reason}" for key, reason in self._failed_checks.items())
            note = f"official page check failed ({reasons})"
        elif self._open_count:
            note = "every open event was confirmed on its official page"
        else:
            note = "no reviewed event is open for registration"
        return {
            "mode": "declared_total",
            "expected_total": self._open_count,
            "status": "partial" if self._failed_checks else "complete",
            "note": note,
            "details": {"failed_checks": dict(self._failed_checks)},
        }

    def _failed_check(self, event: dict[str, Any]) -> str | None:
        """Why the official page does not confirm the event, or None when it does."""
        url = event["page_url"]
        decision = self._robots.decision(url)
        if decision != "allowed":
            return f"robots_{decision}"
        self._sleep(self._robots.delay(url))
        fetched = request_with_retries(
            lambda: self._client.get(url),
            max_retries=_MAX_RETRIES,
            sleeper=self._sleep,
        )
        if fetched.response is None:
            return fetched.terminal_reason or "request_error"
        if fetched.response.status_code != 200:
            return f"http_{fetched.response.status_code}"
        if event["confirm_text"] not in fetched.response.text:
            return "confirm_text_missing"
        return None
