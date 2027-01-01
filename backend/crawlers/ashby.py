"""Ashby ATS adapter (Doc handoffs/PHASE-2-HANDOFF.md sec 5, Part 2.5) -
the third ATS source per the ATS-first crawling strategy (Doc 04 sec 1).
Same shape as GreenhouseAdapter/LeverAdapter (Doc 04 sec 11): the
ingestion pipeline never changes, only the adapter.

Ashby's public JSON endpoint
(`api.ashbyhq.com/posting-api/job-board/{token}`) is the cleanest of the
three sources so far: plain-text description AND a direct `isRemote`
boolean, no location-string heuristics needed to infer it (contrast
crawlers/greenhouse.py's substring-matching fallback).
"""

from typing import Literal

import httpx

from core.adapters import NormalizedListing, RawListing
from core.posting_dates import posting_date_fields
from core.textclean import without_pictures
from crawlers.common import USER_AGENT, build_http_timeout, build_listings, content_hash
from core.normalize import classify_category

# Companies that switched off their public Ashby pages and show their jobs on their own
# site. Ashby still lists the jobs, but every jobs.ashbyhq.com link answers 404. Each
# address below was opened in a browser with ?ashby_jid=<job id> and showed that job with
# its application form (2027-01-01).
OWN_CAREER_PAGES = {
    "didero": "https://www.didero.ai/careers",
    "fortell": "https://www.fortell.com/careers",
    "saronic": "https://www.saronic.com/careers/joblistings",
}


class AshbyAdapter:
    """SourceAdapter for one company's Ashby job board.
    Instantiate per company: AshbyAdapter(board_token=..., company_name=...).
    """

    source_slug = "ashby"
    requires_browser = False

    def __init__(self, board_token: str, company_name: str, timeout: float = 15.0) -> None:
        self.board_token = board_token
        self.company_name = company_name
        self._client = httpx.Client(
            timeout=build_http_timeout(timeout),
            headers={"User-Agent": USER_AGENT},
        )
        self._last_health: Literal["ok", "degraded", "broken"] = "ok"

    def fetch(self) -> list[RawListing]:
        self.last_board_state = "error"
        self.last_http_status: int | None = None
        url = f"https://api.ashbyhq.com/posting-api/job-board/{self.board_token}"
        try:
            response = self._client.get(url)
        except httpx.RequestError:
            self._last_health = "degraded"
            return []

        self.last_http_status = response.status_code
        if response.status_code in {404, 410}:
            self.last_board_state = "not_found"
            self._last_health = "broken"
            return []
        if response.status_code != 200:
            self._last_health = "degraded"
            return []

        try:
            payload = response.json()
        except ValueError:
            self._last_health = "broken"
            return []

        # Unknown board tokens can return 200 error objects, so check shape, not length.
        if (
            not isinstance(payload, dict)
            or "jobs" not in payload
            or not isinstance(payload["jobs"], list)
        ):
            self._last_health = "broken"
            return []

        jobs = payload["jobs"]
        self.last_board_state = "ok" if jobs else "empty"
        self._last_health = "ok"

        if jobs and self._public_pages_are_off(jobs):
            # Not read, rather than empty: the jobs are then checked page by page and
            # closed, instead of staying open with a dead Apply link.
            print(f"ASHBY PAGES OFF: {self.board_token}: {len(jobs)} jobs have no public page")
            self.last_board_state = "error"
            self._last_health = "degraded"
            return []

        listings = build_listings(
            jobs,
            self._raw_listing,
            source_slug=self.source_slug,
        )
        if len(listings) != len(jobs):
            self.last_board_state = "error"
        return listings

    def _public_pages_are_off(self, jobs: list) -> bool:
        """Whether the first and last job both answer "not found" on jobs.ashbyhq.com.

        Two jobs, because one may have closed since Ashby built the list. Any other
        answer, or none, leaves the board as it is.
        """
        if self.board_token.casefold() in OWN_CAREER_PAGES:
            return False
        for job in (jobs[0], jobs[-1]):
            url = job.get("jobUrl") if isinstance(job, dict) else None
            if not isinstance(url, str) or not url.startswith("https://jobs.ashbyhq.com/"):
                return False
            try:
                if self._client.head(url).status_code not in {404, 410}:
                    return False
            except httpx.RequestError:
                return False
        return True

    def _raw_listing(self, job: dict) -> RawListing:
        # Before the hash, so a listing stored with its pictures counts as changed.
        for field in ("descriptionPlain", "descriptionHtml"):
            if job.get(field):
                job[field] = without_pictures(job[field])
        own_page = OWN_CAREER_PAGES.get(self.board_token.casefold())
        if own_page:
            # Also before the hash, so listings stored with the dead link are updated.
            job["ownPageUrl"] = f"{own_page}?ashby_jid={job['id']}"
        return RawListing(
            source_slug=self.source_slug,
            external_id=job["id"],
            source_url=job["jobUrl"],
            content_hash=content_hash(job),
            raw_payload=job,
        )

    def parse(self, raw: RawListing) -> NormalizedListing:
        job = raw.raw_payload
        title = job["title"]

        return NormalizedListing(
            source_slug=self.source_slug,
            external_id=raw.external_id,
            source_url=raw.source_url,
            title=title,
            company_name=self.company_name,
            location=job.get("location"),
            is_remote=job.get("isRemote"),
            category=classify_category(title),
            description_raw=job.get("descriptionPlain") or "",
            apply_url=job.get("ownPageUrl") or job["jobUrl"],
            **posting_date_fields(self.source_slug, job.get("publishedAt")),
            deadline=None,
            deadline_confidence="unknown",
        )

    def health(self) -> Literal["ok", "degraded", "broken"]:
        return self._last_health
