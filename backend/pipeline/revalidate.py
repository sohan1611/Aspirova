"""Fail-open notification of changed opportunity pages to the frontend."""

import logging
import os
import re
import time
from collections.abc import Iterable

import httpx

from core.config import get_settings

logger = logging.getLogger(__name__)

REVALIDATION_BATCH_SIZE = 500
MAX_CHANGED_SLUGS = 5_000
REQUEST_TIMEOUT_SECONDS = 10.0
API_REFRESH_TIMEOUT_SECONDS = 5.0
MAX_SLUG_LENGTH = 120
MAX_ATTEMPTS = 3
SLUG_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
# Cloudflare's "Challenge cloud-hosted scrapers" rule refuses GitHub runners hosted on AWS.
# The zone skips that rule for this header; smoke/conftest.py sends the same one.
FIREWALL_PASS_HEADER = "X-Aspirova-Smoke"
LOCAL_REVALIDATION_WARNING = (
    "Frontend revalidation is not configured locally (REVALIDATE_URL / "
    "REVALIDATE_SECRET missing from backend/.env). The listing page may stay stale for up to 7 days."
)

# Public path selectors accepted by frontend/app/api/revalidate/route.ts.
LANDING_PATHS = (
    "/",
    "/jobs",
    "/internships",
    "/remote",
    "/competitions",
    "/scholarships",
    "/companies",
    "/sitemap.xml",
    "/opportunity/sitemap",
)
PROGRAMME_PATHS = (
    "/",
    "/calendar",
    "/competitions",
    "/programmes",
    "/research",
    "/scholarships",
    "/programme/[slug]",
    "/sitemap.xml",
)
COMPANY_PATHS = ("/opportunity/[slug]", *PROGRAMME_PATHS)


def notify_opportunity_catalog() -> None:
    """Invalidate catalogue-wide edits whose writer does not retain individual slugs."""
    notify_changed((), paths=("/opportunity/[slug]",))


def _request_headers(secret: str) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {secret}"}
    firewall_pass = os.getenv("SMOKE_BYPASS_TOKEN", "").strip()
    if firewall_pass:
        headers[FIREWALL_PASS_HEADER] = firewall_pass
    return headers


def _failure_reason(exc: Exception) -> str:
    """Name the failure without repeating the URL, headers or body."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return type(exc).__name__
    challenged = exc.response.headers.get("cf-mitigated") == "challenge"
    return f"HTTP {exc.response.status_code}" + (", firewall challenge" if challenged else "")


def _notify_batch(url: str, secret: str, key: str, entries: list[str]) -> bool:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = httpx.post(
                url,
                headers=_request_headers(secret),
                json={key: entries},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return True
        except Exception as exc:
            retryable = isinstance(exc, httpx.RequestError) or (
                isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500
            )
            if not retryable or attempt == MAX_ATTEMPTS:
                logger.warning(
                    "Revalidation failed (kind=%s, count=%d, attempts=%d, error=%s)",
                    key,
                    len(entries),
                    attempt,
                    _failure_reason(exc),
                )
                return False
            time.sleep(0.25 * attempt)
    return False


def notify_changed(
    slugs: Iterable[str], *, landing: bool = True, paths: Iterable[str] = ()
) -> dict[str, int | str]:
    """Notify the frontend of changed slugs without ever failing a crawl."""
    result: dict[str, int | str] = {
        "status": "unconfigured",
        "changed": 0,
        "notified": 0,
        "batches": 0,
        "failed_batches": 0,
        "paths_notified": 0,
        "paths_failed": 0,
    }

    try:
        settings = get_settings()
        url = os.getenv("REVALIDATE_URL", settings.revalidate_url).strip()
        secret = os.getenv("REVALIDATE_SECRET", settings.revalidate_secret).strip()
    except Exception as exc:
        logger.warning(
            "Could not read revalidation configuration; notification skipped (error=%s)",
            type(exc).__name__,
        )
        result["status"] = "configuration_error"
        return result

    if not url or not secret:
        return result

    # Sent on every configured crawl, before the per-slug work and independently
    # of it: a crawl changes what the list pages show (new rows, expiries,
    # counts) even when no individual opportunity's own detail page changed, so
    # gating this on a non-empty slug set would leave the lists stale.
    try:
        requested_paths = list(dict.fromkeys([*(LANDING_PATHS if landing else ()), *paths]))
    except Exception as exc:
        logger.warning("Could not collect revalidation paths (error=%s)", type(exc).__name__)
        result["status"] = "collection_error"
        return result
    if requested_paths:
        if _notify_batch(url, secret, "paths", requested_paths):
            result["paths_notified"] = len(requested_paths)
        else:
            result["paths_failed"] = len(requested_paths)

    unique_slugs: list[str] = []
    seen: set[str] = set()
    try:
        for slug in slugs:
            if slug in seen:
                continue
            seen.add(slug)
            unique_slugs.append(slug)
            if len(unique_slugs) > MAX_CHANGED_SLUGS:
                logger.warning(
                    "Revalidating all opportunity routes after %d changed slugs", len(unique_slugs)
                )
                result["changed"] = len(unique_slugs)
                if _notify_batch(url, secret, "paths", ["/opportunity/[slug]"]):
                    result["paths_notified"] += 1
                    result["status"] = "partial" if result["paths_failed"] else "ok"
                else:
                    result["paths_failed"] += 1
                    result["status"] = "failed"
                return result
    except Exception as exc:
        logger.warning(
            "Could not collect changed slugs; revalidation notification skipped (error=%s)",
            type(exc).__name__,
        )
        result["status"] = "collection_error"
        return result

    result["changed"] = len(unique_slugs)
    if not unique_slugs:
        result["status"] = "failed" if result["paths_failed"] else "empty"
        return result

    for offset in range(0, len(unique_slugs), REVALIDATION_BATCH_SIZE):
        batch = unique_slugs[offset : offset + REVALIDATION_BATCH_SIZE]
        result["batches"] += 1
        if _notify_batch(url, secret, "slugs", batch):
            result["notified"] += len(batch)
        else:
            result["failed_batches"] += 1

    if result["failed_batches"] == 0 and result["paths_failed"] == 0:
        result["status"] = "ok"
    elif result["notified"] == 0 and result["paths_notified"] == 0:
        result["status"] = "failed"
    else:
        result["status"] = "partial"
    return result


def refresh_api_details(slugs: Iterable[str]) -> dict[str, int | str]:
    """Replace API detail entries before founder-triggered ISR revalidation.

    Best-effort and bounded like notify_changed. Match the frontend revalidation
    endpoint's slug allowlist before interpolating any path into an HTTP URL.
    """
    result: dict[str, int | str] = {
        "status": "empty",
        "changed": 0,
        "refreshed": 0,
        "failed": 0,
        "invalid": 0,
    }
    unique_slugs: list[str] = []
    seen: set[str] = set()
    try:
        for slug in slugs:
            if (
                not isinstance(slug, str)
                or len(slug) > MAX_SLUG_LENGTH
                or not SLUG_PATTERN.fullmatch(slug)
            ):
                result["invalid"] += 1
                continue
            if slug in seen:
                continue
            seen.add(slug)
            unique_slugs.append(slug)
            if len(unique_slugs) > MAX_CHANGED_SLUGS:
                result["status"] = "skipped_limit"
                result["changed"] = len(unique_slugs)
                return result
    except Exception as exc:
        logger.warning("Could not collect API refresh slugs (error=%s)", type(exc).__name__)
        result["status"] = "collection_error"
        return result
    result["changed"] = len(unique_slugs)
    if not unique_slugs:
        return result
    try:
        base_url = get_settings().api_base_url.strip().rstrip("/")
    except Exception as exc:
        logger.warning("Could not read API refresh configuration (error=%s)", type(exc).__name__)
        result["status"] = "configuration_error"
        return result
    if not base_url:
        result["status"] = "unconfigured"
        return result
    for slug in unique_slugs:
        try:
            response = httpx.get(
                f"{base_url}/opportunity/{slug}",
                headers={"X-Aspirova-Refresh": "1"},
                timeout=API_REFRESH_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            result["refreshed"] += 1
        except Exception as exc:
            result["failed"] += 1
            logger.warning("API detail refresh failed (error=%s)", type(exc).__name__)
    result["status"] = (
        "ok" if result["failed"] == 0 else "partial" if result["refreshed"] else "failed"
    )
    return result
