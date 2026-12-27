"""Unstop aggregator adapter using its public opportunity search API."""

import re
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from typing import Any, Callable, Literal

import httpx

from core.adapters import NormalizedListing, RawListing
from core.posting_dates import posting_date_fields
from core.eligibility import ELIGIBLE_EXPERIENCED_ONLY_META_KEY, is_eligible_experienced_only
from core.domains import http_url
from crawlers.common import (
    RetriedResponse,
    USER_AGENT,
    as_text,
    build_http_timeout,
    build_listings,
    content_hash,
    extract_text,
    is_plausible_deadline,
    request_with_retries,
)

_API_URL = "https://unstop.com/api/public/opportunity/search-result"
_OPPORTUNITY_TYPES = ("internships", "competitions", "hackathons", "jobs", "scholarships")
_PAGE_SIZE = 300
_MAX_PAGES = 8
_MAX_RETRIES = 2
_EDITION_YEAR_RE = re.compile(r"(?<!\d)(?P<start>\d{4})(?:\s*-\s*(?P<end>\d{2}|\d{4}))?(?!\d)")
_SCHOLARSHIP_AID_NOUN_RE = re.compile(
    r"\b("
    r"scholarship(?:-in-aid)?|fellowship|grant|bursary|stipend|"
    r"studentship|endowment"
    r")\b",
    re.IGNORECASE,
)
_SCHOLARSHIP_TEST_LEAD_TITLE_RE = re.compile(
    r"\b("
    r"scholarship(?:-in-aid)?|fellowship|grant|bursary|stipend|"
    r"studentship|endowment"
    r")\b\s*(?:[-:/]\s*)?(?:cum\s+entrance\s+)?(?:test|exam|assessment)\b",
    re.IGNORECASE,
)
_COURSE_PRODUCT_TITLE_RE = re.compile(
    r"\b(bootcamp|masterclass|workshop|webinar|crash\s+course|" r"certification\s+course)\b",
    re.IGNORECASE,
)
# Marketing-funnel vocabulary. Real aid is never described this way, and these
# survived the aid-noun requirement because the word "scholarship" is right
# there in the title: "Lead gen - scholarship events", "Lead to Win: Scholarship
# Edition". Both came off a live Unstop page on 2026-09-01.
_MARKETING_FUNNEL_TITLE_RE = re.compile(
    r"\b(lead\s*gen(?:eration)?|lead\s+to\s+win|campus\s+ambassador|"
    r"referral\s+program(?:me)?|webinar\s+series)\b",
    re.IGNORECASE,
)
_STUDY_ABROAD_LEAD_TITLE_RE = re.compile(
    r"\A\s*(?:study\s+in\s+[^-:]+[-:]\s*)?study\s+abroad\s+"
    r"(?:scholarship(?:-in-aid)?|fellowship|grant|bursary|stipend|studentship|endowment)\b",
    re.IGNORECASE,
)

HealthStatus = Literal["ok", "degraded", "broken"]


class UnstopAdapter:
    """SourceAdapter for Unstop's multi-organizer opportunity feed."""

    source_slug = "unstop"
    requires_browser = False

    def __init__(self, timeout: float = 15.0) -> None:
        self._client = httpx.Client(
            timeout=build_http_timeout(timeout),
            headers={"User-Agent": USER_AGENT},
        )
        self._last_health: HealthStatus = "ok"
        self._stopped_early = False
        self._declared_totals: dict[str, int] = {}
        self._fully_paged_types: set[str] = set()
        self._incomplete_type_reasons: dict[str, str] = {}
        self._request_count = 0
        self._retry_count = 0
        self._retry_reasons: list[str] = []
        self._rejected_low_quality = 0
        self._rejected_low_quality_by_type: dict[str, int] = {}

    @property
    def stopped_early(self) -> bool:
        """Whether the most recent fetch returned a deliberately incomplete
        page set because its crawler deadline or stop signal was reached."""
        return self._stopped_early

    def fetch(
        self,
        *,
        deadline_monotonic: float | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[RawListing]:
        listings: list[RawListing] = []
        seen_ids: set[str] = set()
        degraded = False
        expiry_cutoff = datetime.now(UTC) - timedelta(days=14)
        self._stopped_early = False
        self._declared_totals = {}
        self._fully_paged_types = set()
        self._incomplete_type_reasons = {}
        self._request_count = 0
        self._retry_count = 0
        self._retry_reasons = []
        self._rejected_low_quality = 0
        self._rejected_low_quality_by_type = {}
        current_year = datetime.now(UTC).year

        for opportunity_type in _OPPORTUNITY_TYPES:
            received_count = 0
            for page in range(1, _MAX_PAGES + 1):
                if _should_stop(deadline_monotonic, should_stop):
                    self._record_early_stop(opportunity_type, degraded=degraded)
                    return listings

                result = self._get_page(opportunity_type, page)
                self._request_count += result.attempts_made
                self._retry_count += max(result.attempts_made - 1, 0)
                self._retry_reasons.extend(result.retry_reasons)
                response = result.response
                if response is None:
                    self._mark_type_incomplete(
                        opportunity_type,
                        result.terminal_reason or "request_error",
                    )
                    degraded = True
                    break

                if _should_stop(deadline_monotonic, should_stop):
                    self._record_early_stop(opportunity_type, degraded=degraded)
                    return listings

                if response.status_code == 404:
                    self._mark_type_incomplete(opportunity_type, "http_404")
                    self._last_health = "broken"
                    return listings
                if response.status_code != 200:
                    self._mark_type_incomplete(
                        opportunity_type,
                        result.terminal_reason or f"http_{response.status_code}",
                    )
                    degraded = True
                    break

                try:
                    payload = response.json()
                except ValueError:
                    self._mark_type_incomplete(opportunity_type, "invalid_json")
                    degraded = True
                    break

                items = _opportunity_items(payload)
                if items is None:
                    self._mark_type_incomplete(opportunity_type, "missing_items")
                    degraded = True
                    break
                declared_total = _declared_total(payload)
                if declared_total is not None:
                    self._declared_totals[opportunity_type] = declared_total
                received_count += len(items)
                declared_total = self._declared_totals.get(opportunity_type)
                if not items:
                    self._fully_paged_types.add(opportunity_type)
                    break

                page_listings, malformed = self._page_listings(
                    items,
                    opportunity_type,
                    seen_ids,
                    expiry_cutoff=expiry_cutoff,
                    current_year=current_year,
                )
                listings.extend(page_listings)
                degraded = degraded or malformed

                if (declared_total is not None and page * _PAGE_SIZE >= declared_total) or (
                    declared_total is None and len(items) < _PAGE_SIZE
                ):
                    self._fully_paged_types.add(opportunity_type)
                    break
            else:
                self._mark_type_incomplete(opportunity_type, "page_cap")

            declared_total = self._declared_totals.get(opportunity_type)
            if declared_total is not None and received_count < declared_total * 0.9:
                self._fully_paged_types.discard(opportunity_type)
                self._mark_type_incomplete(opportunity_type, "short_of_declared_total")
                degraded = True

        self._last_health = "degraded" if degraded else "ok"
        return listings

    def _page_listings(
        self,
        items: list[Any],
        opportunity_type: str,
        seen_ids: set[str],
        *,
        expiry_cutoff: datetime,
        current_year: int,
    ) -> tuple[list[RawListing], bool]:
        """The new listings worth keeping from one page, and whether any item was malformed.

        Skips listings whose registration closed before ``expiry_cutoff``, scholarships
        that are not real aid, and ids already in ``seen_ids``, which it updates.
        """
        listings: list[RawListing] = []
        malformed = False
        for item in items:
            if not isinstance(item, dict):
                malformed = True
                continue

            deadline = _registration_deadline(item)
            if deadline is not None and deadline < expiry_cutoff:
                continue
            if opportunity_type == "scholarships" and not is_high_quality_scholarship_title(
                item.get("title"),
                current_year=current_year,
            ):
                self._record_low_quality_rejection(opportunity_type)
                continue

            opportunity_id = item.get("id")
            source_url = as_text(item.get("seo_url"))
            if opportunity_id is None or not source_url:
                malformed = True
                continue

            external_id = str(opportunity_id)
            if external_id in seen_ids:
                continue

            seen_ids.add(external_id)
            # Record WHICH search returned this item — Unstop's per-item
            # "type" is unreliable (internships come back with type="jobs"),
            # so category must be derived from the search opportunity type.
            item["_aspirova_opportunity"] = opportunity_type
            if opportunity_type == "hackathons" or item.get("type") == "hackathons":
                item["_aspirova_registration_v"] = 1
            item_listings = build_listings(
                [item],
                lambda item: RawListing(
                    source_slug=self.source_slug,
                    external_id=external_id,
                    source_url=source_url,
                    content_hash=content_hash(item),
                    raw_payload=item,
                ),
                source_slug=self.source_slug,
            )
            if not item_listings:
                malformed = True
                continue
            listings.extend(item_listings)
        return listings, malformed

    def _record_early_stop(self, opportunity_type: str, *, degraded: bool) -> None:
        self._stopped_early = True
        self._mark_type_incomplete(opportunity_type, "stopped_early")
        # Health is normally applied after the type loop, which an early stop
        # skips. A type that already failed must not be reported healthy just
        # because a LATER type then ran out of budget - unstop hits stopped_early
        # on most runs, so that would quietly hide real degradation.
        self._last_health = "degraded" if degraded else "ok"

    def parse(self, raw: RawListing) -> NormalizedListing:
        opportunity = raw.raw_payload
        organization = opportunity.get("organisation") or {}
        if not isinstance(organization, dict):
            organization = {}

        organizer = extract_text(as_text(organization.get("name"))) or None
        # Category comes from the SEARCH that returned this item (authoritative),
        # not the item's own "type" (Unstop returns internships with type="jobs").
        search_opportunity = as_text(opportunity.get("_aspirova_opportunity")).lower()
        item_type = (as_text(opportunity.get("type")) or "").lower()
        if search_opportunity == "internships":
            category = "internship"
        elif search_opportunity == "jobs":
            # The search type is authoritative EXCEPT when the title plainly
            # contradicts it. Unstop's jobs search returns a small number of
            # listings titled "... Internship" (9 live rows on 2026-09-01:
            # "Business Development Internship", "AI Backend Internship",
            # "Campus Ambassador Internship"), and filing those under Jobs puts
            # an internship in front of someone browsing full-time roles.
            #
            # Deliberately narrow: an explicit intern/internship word in the
            # title only. It does NOT try to reclassify "Trainee", "Apprentice"
            # or "Graduate Programme" - those are genuinely ambiguous, and
            # guessing at them would move far more rows than it fixed.
            category = (
                "internship" if _title_says_internship(as_text(opportunity.get("title"))) else "job"
            )
        elif search_opportunity == "scholarships":
            category = "scholarship"
        elif search_opportunity == "hackathons" or item_type == "hackathons":
            category = "hackathon"
        else:
            category = "competition"
        region = as_text(opportunity.get("region")) or None
        deadline = _registration_deadline(opportunity)
        apply_url = as_text(opportunity.get("seo_url")) or raw.source_url
        role_fields = unstop_role_fields(opportunity) if category in {"internship", "job"} else None
        location = (
            role_fields["location"] if role_fields else _location_from_payload(opportunity, region)
        )

        prizes = opportunity.get("prizes")
        if not isinstance(prizes, list):
            prizes = []
        offers_ppi = any(bool(prize.get("pre_placement_internship")) for prize in prizes)
        offers_ppo = any(bool(prize.get("pre_placement_opportunity")) for prize in prizes)
        # Trim prizes to display essentials — Unstop's raw objects carry pivot/
        # entity internals that bloat every /feed response with no user value.
        trimmed_prizes = [
            {
                "rank": prize.get("rank"),
                "cash": prize.get("cash"),
                "currency": prize.get("currency"),
            }
            for prize in prizes
            if isinstance(prize, dict)
        ]
        # Skills -> a deduped list of plain name strings (raw skills are nested
        # objects with pivot/ai_generated flags — huge payload, no value here).
        skills: list[str] = []
        raw_skills = opportunity.get("required_skills")
        if isinstance(raw_skills, list):
            _seen_skills: set[str] = set()
            for skill in raw_skills:
                name = (
                    as_text(skill.get("skill_name") or skill.get("skill"))
                    if isinstance(skill, dict)
                    else as_text(skill)
                ).strip()
                if name and name.lower() not in _seen_skills:
                    _seen_skills.add(name.lower())
                    skills.append(name)

        meta: dict[str, Any] = {
            "platform": "unstop",
            "organizer": organizer,
            "type": item_type or search_opportunity,
            "subtype": opportunity.get("subtype"),
            "mode": region,
            "prizes": trimmed_prizes,
            "offers_ppi": offers_ppi,
            "offers_ppo": offers_ppo,
            "register_count": opportunity.get("registerCount"),
            "skills": skills,
            "is_paid": opportunity.get("isPaid"),
        }
        filters_meta = _filters_meta(opportunity.get("filters"))
        if filters_meta:
            meta.update(filters_meta)

        if role_fields:
            meta.update(role_fields["meta"])
        elif category in {"competition", "hackathon", "scholarship"}:
            meta.update(unstop_team_fields(opportunity))
            requirements = opportunity.get("regnRequirements")
            if category == "hackathon" and isinstance(requirements, dict):
                start = _parse_iso_datetime(
                    requirements.get("start_regn_dt"), require_timezone=True
                )
                end = _parse_iso_datetime(requirements.get("end_regn_dt"), require_timezone=True)
                if (
                    start is not None
                    and end is not None
                    and start < end
                    and is_plausible_deadline(end)
                ):
                    meta["registration_start_epoch"] = int(start.timestamp())
                    meta["registration_end_epoch"] = int(end.timestamp())

        return NormalizedListing(
            source_slug=self.source_slug,
            external_id=raw.external_id,
            source_url=raw.source_url,
            title=extract_text(as_text(opportunity.get("title"))),
            company_name=organizer or "Unstop",
            company_domain=None,
            company_logo_url=(
                (http_url(organization.get("logoUrl2")) or http_url(organization.get("logoUrl")))
                if organizer
                else None
            ),
            location=location,
            country=role_fields["country"] if role_fields else None,
            is_remote=(
                role_fields["is_remote"] if role_fields else (region or "").lower() == "online"
            ),
            category=category,
            description_raw=extract_text(as_text(opportunity.get("details"))),
            apply_url=apply_url,
            **posting_date_fields(
                self.source_slug, opportunity.get("approved_date"), _parse_approved_date
            ),
            deadline=deadline,
            meta=meta,
            deadline_confidence="explicit" if deadline is not None else "unknown",
        )

    def health(self) -> HealthStatus:
        return self._last_health

    def coverage(self) -> dict[str, Any]:
        declared_totals = getattr(self, "_declared_totals", {})
        fully_paged_type_set = getattr(self, "_fully_paged_types", set())
        incomplete_reasons = getattr(self, "_incomplete_type_reasons", {})
        rejected_low_quality = getattr(self, "_rejected_low_quality", 0)
        rejected_low_quality_by_type = getattr(self, "_rejected_low_quality_by_type", {})
        fully_paged_types = [
            opportunity_type
            for opportunity_type in _OPPORTUNITY_TYPES
            if opportunity_type in fully_paged_type_set
        ]
        incomplete_type_reasons = {
            opportunity_type: incomplete_reasons.get(opportunity_type, "not_reached")
            for opportunity_type in _OPPORTUNITY_TYPES
            if opportunity_type not in fully_paged_type_set
        }
        missing_declared_totals = [
            opportunity_type
            for opportunity_type in _OPPORTUNITY_TYPES
            if opportunity_type not in declared_totals
        ]
        details: dict[str, Any] = {
            "declared_totals_by_type": dict(declared_totals),
            "fully_paged_types": fully_paged_types,
            "rejected_low_quality": rejected_low_quality,
        }
        if rejected_low_quality_by_type:
            details["rejected_low_quality_by_type"] = dict(rejected_low_quality_by_type)
        if incomplete_type_reasons:
            details["incomplete_type_reasons"] = incomplete_type_reasons
        if missing_declared_totals:
            details["missing_declared_totals"] = missing_declared_totals
        details["requests_made"] = getattr(self, "_request_count", 0)
        if getattr(self, "_retry_count", 0):
            details["retry_attempts"] = self._retry_count
            details["retry_reasons"] = self._retry_reasons

        return {
            "mode": "declared_type_totals",
            "expected_total": None,
            "status": (
                "complete" if len(fully_paged_types) == len(_OPPORTUNITY_TYPES) else "partial"
            ),
            "note": (
                "Unstop opportunity types overlap, so summed per-type totals "
                "are not a valid distinct-listing denominator."
            ),
            "details": details,
        }

    def _mark_type_incomplete(self, opportunity_type: str, reason: str) -> None:
        self._incomplete_type_reasons.setdefault(opportunity_type, reason)

    def _record_low_quality_rejection(self, opportunity_type: str) -> None:
        self._rejected_low_quality += 1
        self._rejected_low_quality_by_type[opportunity_type] = (
            self._rejected_low_quality_by_type.get(opportunity_type, 0) + 1
        )

    def _get_page(self, opportunity_type: str, page: int) -> RetriedResponse:
        return request_with_retries(
            lambda: self._client.get(
                _API_URL,
                params={
                    "opportunity": opportunity_type,
                    "oppstatus": "open",
                    "per_page": _PAGE_SIZE,
                    "page": page,
                },
            ),
            max_retries=_MAX_RETRIES,
            sleeper=sleep,
        )


def _should_stop(deadline_monotonic: float | None, should_stop: Callable[[], bool] | None) -> bool:
    if deadline_monotonic is not None and monotonic() >= deadline_monotonic:
        return True
    return should_stop() if should_stop is not None else False


def _opportunity_items(payload: Any) -> list[Any] | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    items = data.get("data")
    if not isinstance(items, list):
        return None
    return items


_INTERNSHIP_TITLE_RE = re.compile(r"(^|[^a-z])interns?(hip)?s?([^a-z]|$)", re.IGNORECASE)


def _title_says_internship(title: Any) -> bool:
    """Does the title explicitly name itself an internship?

    Word-boundary anchored on BOTH sides so it cannot fire on "International",
    "Internal" or "Interns" inside a longer word - the same lookalike trap the
    reputed-organiser regex in core/organisers.py exists to avoid.
    """
    text = as_text(title)
    return bool(text) and _INTERNSHIP_TITLE_RE.search(text) is not None


def _declared_total(payload: Any) -> int | None:
    containers: list[Any] = [payload]
    if isinstance(payload, dict):
        for key in ("data", "meta", "pagination"):
            nested = payload.get(key)
            if isinstance(nested, dict):
                containers.append(nested)

    for container in containers:
        if not isinstance(container, dict):
            continue
        for key in ("total", "total_count", "totalCount", "recordsTotal"):
            value = container.get(key)
            if value is None:
                continue
            try:
                return max(int(value), 0)
            except (TypeError, ValueError):
                return None
    return None


def is_high_quality_scholarship_title(title: Any, *, current_year: int) -> bool:
    """Return whether a scholarship title is current and shaped like financial aid."""
    text = as_text(title)
    if not text or not _SCHOLARSHIP_AID_NOUN_RE.search(text):
        return False

    latest_year = _latest_edition_year(text)
    if latest_year is not None and latest_year < current_year:
        return False
    if _STUDY_ABROAD_LEAD_TITLE_RE.search(text):
        return False
    # Lead magnets say the aid noun is for a test/exam/assessment, as in
    # "Scholarship Test". Award names can contain exam acronyms before the aid
    # noun, such as "IBSAT Scholarship", so the order is deliberate.
    if _SCHOLARSHIP_TEST_LEAD_TITLE_RE.search(text):
        return False
    if _MARKETING_FUNNEL_TITLE_RE.search(text):
        return False

    # Do not match bare "course": real scholarships can fund degree course fees.
    # These standalone product labels name the offering itself in Unstop titles,
    # so a match is a training listing, not a scholarship listing.
    return _COURSE_PRODUCT_TITLE_RE.search(text) is None


def _latest_edition_year(title: str) -> int | None:
    years: list[int] = []
    for match in _EDITION_YEAR_RE.finditer(title):
        start_year = int(match.group("start"))
        years.append(start_year)
        end_year = match.group("end")
        if end_year:
            years.append(_range_end_year(start_year, end_year))
    return max(years) if years else None


def _range_end_year(start_year: int, end_year_text: str) -> int:
    if len(end_year_text) == 4:
        return int(end_year_text)

    end_year = (start_year // 100) * 100 + int(end_year_text)
    if end_year < start_year:
        end_year += 100
    return end_year


def unstop_team_fields(opportunity: dict[str, Any]) -> dict[str, int]:
    requirements = opportunity.get("regnRequirements")
    if not isinstance(requirements, dict):
        return {}
    return {
        key: value
        for key, field in (("team_min", "min_team_size"), ("team_size", "max_team_size"))
        if type(value := requirements.get(field)) is int and value > 0
    }


def unstop_role_fields(opportunity: dict[str, Any]) -> dict[str, Any]:
    """Shared role fields for ingestion and the existing-row backfill."""
    detail = opportunity.get("jobDetail")
    has_detail = isinstance(detail, dict)
    detail = detail if has_detail else {}
    return {
        "location": _role_location(opportunity, detail),
        "country": _role_country(opportunity),
        "is_remote": (
            detail.get("type") == "wfh"
            if has_detail
            else as_text(opportunity.get("region")).lower() == "online"
        ),
        "meta": _role_meta(
            detail,
            internship=(
                opportunity.get("subtype") == "internships"
                or _title_says_internship(as_text(opportunity.get("title")))
            ),
        ),
    }


def _role_location(opportunity: dict[str, Any], detail: dict[str, Any]) -> str | None:
    locations = detail.get("locations")
    names = (
        [name.strip() for name in locations if isinstance(name, str) and name.strip()]
        if isinstance(locations, list)
        else []
    )
    if not names:
        locations = opportunity.get("locations")
        if isinstance(locations, list):
            names = [
                ", ".join(
                    part
                    for part in (as_text(place.get("city")), as_text(place.get("state")))
                    if part
                )
                for place in locations
                if isinstance(place, dict)
            ]
    deduped: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            deduped.append(name)
    if deduped:
        return "; ".join(deduped)
    return "Work from home" if detail.get("type") == "wfh" else None


def _role_country(opportunity: dict[str, Any]) -> str | None:
    locations = opportunity.get("locations")
    if isinstance(locations, list):
        for place in locations:
            if isinstance(place, dict):
                country = as_text(place.get("country")).casefold()
                if country and country not in {"india", "in", "ind"}:
                    return None
    # Unstop presents these internships and jobs as roles in India.
    return "IN"


def _role_meta(detail: dict[str, Any], *, internship: bool) -> dict[str, Any]:
    meta = {
        key: detail[field]
        for key, field in (("work_mode", "type"), ("timing", "timing"))
        if detail.get(field)
    }
    compensation = _role_compensation(detail, internship=internship)
    if compensation is not None:
        meta["compensation"] = compensation
    return meta


# Employers type these fields by hand. A yearly figure under a lakh is a slip (₹4,000
# "annually"), and an internship at this monthly level has been a whole-programme stipend
# ("up to ₹75,000" for 75 days). Say it's paid rather than print a wrong amount.
_MIN_PLAUSIBLE_YEARLY_INR = 100_000
_MIN_IMPLAUSIBLE_INTERN_MONTHLY_INR = 60_000


def _role_compensation(detail: dict[str, Any], *, internship: bool) -> dict[str, Any] | None:
    if detail.get("paid_unpaid") == "unpaid":
        return {"unpaid": True, "source": "unstop"}
    period = {"monthly": "month", "annually": "year"}.get(detail.get("pay_in"))
    maximum = detail.get("max_salary")
    if (
        detail.get("paid_unpaid") != "paid"
        or not detail.get("show_salary")
        or detail.get("not_disclosed")
        or not isinstance(maximum, (int, float))
        or not maximum > 0
        or detail.get("currency") != "fa-rupee"
        or period is None
    ):
        return None
    if (period == "year" and maximum < _MIN_PLAUSIBLE_YEARLY_INR) or (
        internship and period == "month" and maximum >= _MIN_IMPLAUSIBLE_INTERN_MONTHLY_INR
    ):
        return {"paid": True, "source": "unstop"}
    return {
        "min": detail.get("min_salary") or maximum,
        "max": maximum,
        "currency": "INR",
        "period": period,
        "source": "unstop",
    }


def _location_from_payload(opportunity: dict[str, Any], region: str | None) -> str | None:
    if (region or "").lower() == "online":
        return "Online"

    address = opportunity.get("address_with_country_logo")
    if not isinstance(address, dict):
        return None

    parts = [
        as_text(address.get("city")),
        as_text(address.get("state")),
        _country_name(address.get("country")),
    ]
    location = ", ".join(part for part in parts if part)
    return location or None


def _country_name(country: Any) -> str:
    if isinstance(country, dict):
        return as_text(country.get("name"))

    text = as_text(country)
    if len(text) in {2, 3} and text.isalpha():
        return ""
    return text


def _parse_iso_datetime(value: Any, *, require_timezone: bool = False) -> datetime | None:
    text = as_text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None if require_timezone else parsed.replace(tzinfo=UTC)
    return parsed


_APPROVED_DATE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})\s*(?:GMT|UTC)?\s*([+-]\d{2}:?\d{2})$"
)


def _parse_approved_date(value: Any) -> datetime | None:
    """When the listing went live on Unstop: ``approved_date``.

    The live search API sends it as "2026-11-10 17:47:40 GMT+0530" (checked
    2026-11-10). A timestamp without an offset is ambiguous (IST or UTC), so it
    is treated as unknown, as is a future or implausibly old date.
    """
    text = as_text(value)
    if not text:
        return None
    match = _APPROVED_DATE_RE.match(text)
    if match:
        day, clock, offset = match.groups()
        try:
            parsed = datetime.strptime(
                f"{day} {clock} {offset.replace(':', '')}", "%Y-%m-%d %H:%M:%S %z"
            )
        except ValueError:
            return None
    else:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
    parsed = parsed.astimezone(UTC)
    if parsed.year < 2000 or parsed > datetime.now(UTC) + timedelta(days=1):
        return None
    return parsed


def _registration_deadline(item: Any) -> datetime | None:
    """The real deadline is when REGISTRATION closes (regnRequirements.end_regn_dt),
    NOT end_date — which is the event's final-round date and can be months later.
    Using end_date made closed-registration contests look open. Fall back to
    end_date only when the registration window is missing."""
    if not isinstance(item, dict):
        return None
    reqs = item.get("regnRequirements")
    candidate = None
    if isinstance(reqs, dict):
        regn = _parse_iso_datetime(reqs.get("end_regn_dt"))
        if regn is not None:
            candidate = regn
    if candidate is None:
        candidate = _parse_iso_datetime(item.get("end_date"))
    return candidate if is_plausible_deadline(candidate) else None


def _filters_meta(filters: Any) -> dict[str, Any]:
    if not isinstance(filters, list) or not filters:
        return {}

    eligibility = _filter_names(filters, "eligible")
    categories = _filter_names(filters, "category")
    return {
        "eligibility": eligibility,
        ELIGIBLE_EXPERIENCED_ONLY_META_KEY: is_eligible_experienced_only(eligibility),
        "categories": categories,
    }


def _filter_names(filters: list[Any], filter_type: str) -> list[str]:
    names: list[str] = []
    for filter_item in filters:
        if not isinstance(filter_item, dict) or filter_item.get("type") != filter_type:
            continue
        name = filter_item.get("name")
        if isinstance(name, str) and name:
            names.append(name)
    return names
