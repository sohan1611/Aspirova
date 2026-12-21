"""HackerEarth aggregator adapter using its public events endpoint."""

from datetime import datetime
from time import sleep
from typing import Any, Literal
from urllib.parse import urljoin

import httpx

from core.adapters import NormalizedListing, RawListing
from core.posting_dates import first_date_value, posting_date_fields
from crawlers.common import (
    USER_AGENT,
    as_text,
    build_http_timeout,
    build_listings,
    content_hash,
    extract_text,
    is_plausible_deadline,
    iso_or_none,
    parse_epoch_or_iso_datetime,
    request_with_retries,
)

_BASE_URL = "https://www.hackerearth.com"
_API_URL = f"{_BASE_URL}/chrome-extension/events/"
_MAX_RETRIES = 1

HealthStatus = Literal["ok", "degraded", "broken"]


class HackerEarthAdapter:
    """SourceAdapter for HackerEarth challenge events."""

    source_slug = "hackerearth"
    requires_browser = False

    def __init__(self, timeout: float = 15.0) -> None:
        self._client = httpx.Client(
            timeout=build_http_timeout(timeout),
            headers={"User-Agent": USER_AGENT},
        )
        self._last_health: HealthStatus = "ok"
        self._raw_count = 0
        self._request_count = 0
        self._retry_count = 0
        self._retry_reasons: list[str] = []
        self._terminal_reason: str | None = None

    def fetch(self) -> list[RawListing]:
        self._raw_count = 0
        self._request_count = 0
        self._retry_count = 0
        self._retry_reasons = []
        self._terminal_reason = None

        result = request_with_retries(
            lambda: self._client.get(_API_URL),
            max_retries=_MAX_RETRIES,
            sleeper=sleep,
        )
        self._request_count = result.attempts_made
        self._retry_count = max(result.attempts_made - 1, 0)
        self._retry_reasons = list(result.retry_reasons)
        response = result.response
        if response is None:
            self._terminal_reason = result.terminal_reason or "request_error"
            self._last_health = "degraded"
            return []

        if response.status_code == 404:
            self._terminal_reason = "http_404"
            self._last_health = "broken"
            return []
        if response.status_code != 200:
            self._terminal_reason = result.terminal_reason or f"http_{response.status_code}"
            self._last_health = "degraded"
            return []

        try:
            payload = response.json()
        except ValueError:
            self._terminal_reason = (
                "empty_response" if not response.text.strip() else "invalid_json"
            )
            self._last_health = "degraded"
            return []

        if not isinstance(payload, dict):
            self._terminal_reason = "non_object_payload"
            self._last_health = "degraded"
            return []
        events = payload.get("response")
        if not isinstance(events, list):
            self._terminal_reason = "missing_events"
            self._last_health = "degraded"
            return []

        self._raw_count = len(events)
        if not events:
            self._terminal_reason = (
                "empty_feed_after_retry" if self._retry_reasons else "empty_feed"
            )
            self._last_health = "degraded"
            return []

        listings = build_listings(events, self._build_raw_listing, source_slug=self.source_slug)
        if len(listings) == len(events):
            self._last_health = "ok"
        else:
            self._terminal_reason = "malformed_events"
            self._last_health = "degraded"
        return listings

    def parse(self, raw: RawListing) -> NormalizedListing:
        event = raw.raw_payload
        title = extract_text(as_text(event.get("title")))
        challenge_type = as_text(event.get("challenge_type"))
        deadline = _event_deadline(event)

        return NormalizedListing(
            source_slug=self.source_slug,
            external_id=raw.external_id,
            source_url=raw.source_url,
            title=title,
            company_name="HackerEarth",
            company_domain="hackerearth.com",
            location="Online",
            is_remote=True,
            category=_category(challenge_type),
            description_raw=extract_text(as_text(event.get("description"))),
            apply_url=raw.source_url,
            **posting_date_fields(
                self.source_slug,
                first_date_value(event.get("start_timestamp"), event.get("start_time")),
                parse_epoch_or_iso_datetime,
            ),
            deadline=deadline,
            meta={
                "platform": "hackerearth",
                "challenge_type": challenge_type,
                "event_status": event.get("status"),
                "starts_at": iso_or_none(
                    parse_epoch_or_iso_datetime(
                        event.get("start_timestamp") or event.get("start_time")
                    )
                ),
                "ends_at": iso_or_none(deadline),
            },
            deadline_confidence="explicit" if deadline is not None else "unknown",
        )

    def health(self) -> HealthStatus:
        return self._last_health

    def coverage(self) -> dict[str, Any]:
        note = "source declares no total"
        if self._terminal_reason:
            if self._terminal_reason == "empty_feed":
                terminal_note = "feed returned zero events"
            else:
                terminal_note = f"fetch ended with {self._terminal_reason}"
            if self._retry_reasons:
                terminal_note = f"{terminal_note} after {self._retry_reasons[-1]}"
            note = f"{note}; {terminal_note}"

        details: dict[str, Any] = {
            "raw_count": self._raw_count,
            "requests_made": self._request_count,
            "terminal_reason": self._terminal_reason,
        }
        if self._retry_count:
            details["retry_attempts"] = self._retry_count
            details["retry_reasons"] = self._retry_reasons

        coverage: dict[str, Any] = {
            "mode": "unknown",
            "expected_total": None,
            "note": note,
            "details": details,
        }
        if self._terminal_reason:
            coverage["status"] = "partial"
        return coverage

    def _build_raw_listing(self, event: dict[str, Any]) -> RawListing:
        source_url = urljoin(_BASE_URL, as_text(event.get("url")))
        if not source_url:
            raise KeyError("url")
        return RawListing(
            source_slug=self.source_slug,
            external_id=str(event.get("id") or event.get("slug") or source_url),
            source_url=source_url,
            content_hash=content_hash(event),
            raw_payload=event,
        )


def _category(challenge_type: str) -> str:
    return "hackathon" if "hackathon" in challenge_type.lower() else "competition"


def _event_deadline(event: dict[str, Any]) -> datetime | None:
    deadline = parse_epoch_or_iso_datetime(
        event.get("end_timestamp") or event.get("end_time") or event.get("end")
    )
    return deadline if is_plausible_deadline(deadline) else None
