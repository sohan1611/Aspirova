"""API response schemas. Outbound apply_url is always present on detail
responses - the canonical opportunity page links to the real source, never
mirrors it (Doc 01 sec 7 R1, Doc 04 sec 10)."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from core.opportunity_filters import ROLE_TERMS
from core import models
from core.eligibility_profile import validate_eligibility_details
from core.freshness import FreshnessReason, FreshnessState, cadence, public_freshness
from core.destination import DestinationKind, classify_destination
from core.eligibility_facts import campus_restriction
from core.hiring_calendar import DeadlinePrecision
from core.listing_safety import safety_flag
from core.listing_quality import derive_listing_quality, findings
from core.listing_corrections import public_corrections, public_listing_meta
from core.posting_dates import PostedAtKind
from core.referral import ReferralReason
from core.role_level import RoleLevel, RoleLevelSource, classify_role_level
from core.unsubscribe import NOTIFICATION_PREFERENCE_KEYS

FilterValue = Annotated[str, Field(max_length=300)]


class CompanySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    slug: str
    name: str
    domain: str | None = None
    logo_url: str | None = None


class CompanyListItem(BaseModel):
    slug: str
    name: str
    domain: str | None = None
    logo_url: str | None = None
    active_count: int


class SitemapOpportunity(BaseModel):
    slug: str
    last_seen_at: datetime


class SitemapCompany(BaseModel):
    slug: str


class ListingSafety(BaseModel):
    kind: Literal["scam", "recalled"]
    note: str
    source_url: str | None = None
    flagged_at: datetime


class RoleLevelSchema(BaseModel):
    level: RoleLevel
    evidence: str | bool | None
    source: RoleLevelSource


class OpportunityListItem(BaseModel):
    slug: str
    title: str
    company: CompanySummary | None
    category: str | None
    source: str | None = None
    location: str | None
    country: str | None = None
    is_remote: bool | None
    deadline: datetime | None
    closed_at: datetime | None
    deadline_confidence: str
    posted_at: datetime | None
    posted_at_kind: PostedAtKind | None = None
    last_seen_at: datetime
    first_seen_at: datetime | None = None
    is_hidden: bool
    summary: str | None = None
    meta: dict | None = None
    safety: ListingSafety | None = None
    status: str = "active"
    eligibility: dict | None = None
    destination_facts: dict | None = None
    last_verified_at: datetime | None = None
    freshness: FreshnessState | None = None
    freshness_reason: FreshnessReason | None = None
    stale_after_hours: int | None = None
    target_after_hours: int | None = None
    role_level: RoleLevelSchema
    similar_fallback: bool | None = None

    @field_validator("location")
    @classmethod
    def _clean_location(cls, value: str | None) -> str | None:
        if value is None:
            return None
        seen: set[str] = set()
        parts: list[str] = []
        for raw in value.split(","):
            segment = raw.strip()
            if not segment:
                continue
            key = segment.casefold()
            if key in seen:
                continue
            seen.add(key)
            parts.append(segment)
        return ", ".join(parts) or None

    @classmethod
    def from_model(cls, o: "models.Opportunity") -> "OpportunityListItem":
        state, reason, verified = public_freshness(o)
        policy = cadence(o.primary_source)
        return cls(
            slug=o.slug,
            title=o.title,
            company=CompanySummary.model_validate(o.company) if o.company else None,
            category=o.category,
            source=o.primary_source,
            location=o.location,
            country=o.country,
            is_remote=o.is_remote,
            deadline=o.deadline,
            closed_at=o.closed_at,
            deadline_confidence=o.deadline_confidence,
            posted_at=o.posted_at,
            posted_at_kind=o.posted_at_kind,
            last_seen_at=o.last_seen_at,
            first_seen_at=o.first_seen_at,
            is_hidden=o.is_hidden,
            summary=o.summary,
            meta=public_listing_meta(o.meta),
            safety=safety_flag(o),
            status=o.status or "active",
            eligibility=o.eligibility_facts,
            destination_facts=o.destination_facts,
            last_verified_at=verified,
            freshness=state,
            freshness_reason=reason,
            stale_after_hours=policy.stale_hours,
            target_after_hours=policy.target_hours,
            role_level=RoleLevelSchema.model_validate(
                classify_role_level(o.title, o.category, o.meta, o.slug, quality=o.listing_quality)
            ),
        )


class ProgrammeEditionItem(BaseModel):
    year: int
    status: str
    opens_at: datetime | None
    closes_at: datetime | None
    closes_precision: DeadlinePrecision | None = None
    closes_timezone: str | None = None
    source_url: str | None
    verified_at: datetime | None
    notes: str | None

    @classmethod
    def from_model(cls, edition: "models.ProgrammeEdition") -> "ProgrammeEditionItem":
        # Status is reported exactly as stored; never infer "open" from dates.
        return cls(
            year=edition.year,
            status=edition.status,
            opens_at=edition.opens_at,
            closes_at=edition.closes_at,
            closes_precision=edition.closes_precision,
            closes_timezone=edition.closes_timezone,
            source_url=edition.source_url,
            verified_at=edition.verified_at,
            notes=edition.notes,
        )


class ProgrammeListItem(BaseModel):
    slug: str
    name: str
    organiser: str
    company: CompanySummary | None = None
    category: str
    country: str | None
    url: str
    description: str | None
    typical_window: str | None
    tags: list[str] = []
    match_count: int = 0
    current_edition: ProgrammeEditionItem | None

    @classmethod
    def from_model(
        cls,
        programme: "models.Programme",
        *,
        current_edition: "models.ProgrammeEdition | None" = None,
        match_count: int = 0,
    ) -> "ProgrammeListItem":
        return cls(
            slug=programme.slug,
            name=programme.name,
            organiser=programme.organiser,
            company=CompanySummary.model_validate(programme.company) if programme.company else None,
            category=programme.category,
            country=programme.country,
            url=programme.url,
            description=programme.description,
            typical_window=programme.typical_window,
            tags=list(programme.tags or []),
            match_count=match_count,
            current_edition=(
                ProgrammeEditionItem.from_model(current_edition)
                if current_edition is not None
                else None
            ),
        )


class ProgrammeDetail(ProgrammeListItem):
    eligibility: str | None
    editions: list[ProgrammeEditionItem]

    @classmethod
    def from_model(cls, programme: "models.Programme") -> "ProgrammeDetail":
        editions = sorted(programme.editions, key=lambda edition: edition.year, reverse=True)
        current_edition = next(
            (edition for edition in editions if edition.status != "discontinued"),
            None,
        )
        base = ProgrammeListItem.from_model(programme, current_edition=current_edition)
        return cls(
            **base.model_dump(),
            eligibility=programme.eligibility,
            editions=[ProgrammeEditionItem.from_model(edition) for edition in editions],
        )


class ApplyDestinationSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: DestinationKind
    host: str | None
    label: str | None


class SavedOpportunityItem(OpportunityListItem):
    bookmark_status: str
    note: str | None
    status_date: date | None
    status_changed_at: datetime | None
    apply_url: str
    destination: ApplyDestinationSchema

    @classmethod
    def from_models(
        cls, opportunity: "models.Opportunity", bookmark: "models.Bookmark"
    ) -> "SavedOpportunityItem":
        base = OpportunityListItem.from_model(opportunity)
        return cls(
            **base.model_dump(),
            bookmark_status=bookmark.status,
            note=bookmark.note,
            status_date=bookmark.status_date,
            status_changed_at=bookmark.status_changed_at,
            apply_url=opportunity.apply_url,
            destination=ApplyDestinationSchema.model_validate(
                classify_destination(
                    opportunity.apply_url,
                    opportunity.company.domain if opportunity.company else None,
                )
            ),
        )


class NotificationItem(BaseModel):
    id: int
    type: str
    title: str
    body: str
    opportunity_slug: str | None
    programme_slug: str | None = None
    opportunity_title: str | None
    company_name: str | None
    created_at: datetime
    read: bool


class NotificationsResponse(BaseModel):
    items: list[NotificationItem]
    unread: int
    next_cursor: str | None = None


class MarkNotificationsReadRequest(BaseModel):
    ids: list[Annotated[int, Field(strict=True, gt=0, lt=2**63)]] | None = Field(
        default=None, max_length=100
    )


class BookmarkStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: (
        Literal[
            "saved",
            "planned",
            "applied",
            "assessment",
            "interviewing",
            "offer",
            "rejected",
            "archived",
        ]
        | None
    ) = None
    note: str | None = Field(default=None, max_length=1000)
    status_date: date | None = None

    @field_validator("status", mode="before")
    @classmethod
    def _status_not_null(cls, value: object) -> object:
        # Omission leaves the current stage alone; an explicit null is not a stage.
        if value is None:
            raise ValueError("status cannot be null")
        return value

    @field_validator("status_date", mode="before")
    @classmethod
    def _calendar_date(cls, value: object) -> date | None:
        if value is None or (isinstance(value, date) and not isinstance(value, datetime)):
            return value
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("status_date must be a calendar date (YYYY-MM-DD)")
        return date.fromisoformat(value)


class SavedSearchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=64)
    kind: str | None = Field(default=None, max_length=64)
    remote: bool | None = None
    scope: str | None = Field(default=None, max_length=64)
    country: str | None = Field(default=None, max_length=2)
    source: str | None = Field(default=None, max_length=64)
    experience: str | None = Field(default=None, max_length=64)
    grad_year: int | None = Field(default=None, ge=2015, le=2035)
    stage: (
        list[Literal["school", "undergraduate", "postgraduate", "doctoral", "recent_graduate"]]
        | None
    ) = Field(default=None, max_length=50)
    degree: Literal["diploma", "bachelor", "master", "doctorate"] | None = None
    campus: str | None = Field(default=None, max_length=120)
    work_authorization: list[Annotated[str, Field(pattern="^[A-Za-z]{2}$")]] | None = Field(
        default=None, max_length=12
    )
    eligibility_stated: bool | None = None
    visa: Literal["needs"] | None = None
    location: list[Annotated[str, Field(max_length=80)]] | None = Field(default=None, max_length=5)
    role: str | None = Field(default=None, max_length=64)
    paid: bool | None = None
    min_stipend: int | None = None
    part_time: bool | None = None
    max_duration: int | None = None
    job_offer: bool | None = None
    comp_type: list[FilterValue] | None = Field(default=None, max_length=50)
    registration: str | None = Field(default=None, max_length=64)
    deadline_within: int | None = None
    organiser_type: list[FilterValue] | None = Field(default=None, max_length=50)
    mode: list[FilterValue] | None = Field(default=None, max_length=50)
    prize_min: int | None = None
    status: str | None = Field(default=None, max_length=64)


class SavedSearchCreate(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    params: SavedSearchParams
    alerts_enabled: bool = True


class SavedSearchItem(BaseModel):
    id: int
    name: str | None
    params: SavedSearchParams
    alerts_enabled: bool
    last_alerted_at: datetime | None
    created_at: datetime

    @field_serializer("params")
    def serialize_params(self, params: SavedSearchParams) -> dict:
        return params.model_dump(exclude_none=True)


class SavedSearchUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=80)
    params: SavedSearchParams | None = None
    alerts_enabled: bool | None = None


class ResumeUploadRequest(BaseModel):
    resume_text: str = Field(min_length=1, max_length=100_000)


class ResumeUploadResponse(BaseModel):
    version: int


ReferralClaimReason = ReferralReason


class ReferralMeResponse(BaseModel):
    invite_code: str
    referral_count: int
    reward_active_until: datetime | None


class ReferralClaimRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class ReferralClaimResponse(BaseModel):
    referred: bool
    reason: ReferralClaimReason


class MatchItem(BaseModel):
    opportunity: OpportunityListItem
    score: float


class CopilotRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2_000)

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must not be blank")
        return normalized


class CopilotSource(BaseModel):
    slug: str
    title: str
    company: str | None


class CopilotResponse(BaseModel):
    answer: str
    sources: list[CopilotSource]
    cached: bool
    degraded: bool


class ReopenEstimateSchema(BaseModel):
    window: str
    basis: Literal["historical", "curated"]
    note: str


class ListingCorrection(BaseModel):
    at: datetime
    field: str
    summary: str


def _quality_notice(opportunity: models.Opportunity, quality: dict) -> str | None:
    for issue in findings(quality, opportunity.meta, severity="conflict"):
        if issue["code"] == "past_year_title" and opportunity.posted_at:
            year = re.search(r"\b20\d{2}\b", issue["evidence"])
            if year:
                posted = opportunity.posted_at
                return (
                    f"The title says {year[0]} but this was posted in {posted:%B %Y}. "
                    "Check the original page before you apply."
                )
        if issue["code"] == "seniority_conflict":
            return (
                f"The description names the role as {issue['evidence']}. "
                "Check the original page before you apply."
            )
        return (
            "The listing type and description disagree. Check the original page before you apply."
        )
    return None


class OpportunityDetail(OpportunityListItem):
    corrections: list[ListingCorrection] = []
    quality_notice: str | None = None
    destination: ApplyDestinationSchema
    description_raw: str
    apply_url: str
    skills: list[str] = []
    reopen_estimate: ReopenEstimateSchema | None = None
    is_stale: bool = False
    # Used by the frontend to explain staleness honestly when posted_at is
    # missing - never presented as a posted date, only as "first found".
    first_seen_at: datetime

    @classmethod
    def from_model(
        cls,
        o: "models.Opportunity",
        *,
        reopen_estimate: ReopenEstimateSchema | None = None,
        is_stale: bool = False,
        now: datetime | None = None,
    ) -> "OpportunityDetail":
        quality = o.listing_quality or derive_listing_quality(o)
        eligibility = o.eligibility_facts
        if o.listing_quality is None:
            campus = campus_restriction(o.title, o.description_raw)
            if campus:
                eligibility = {**(eligibility or {"v": 1}), "campuses": campus}
        state, reason, verified = public_freshness(o, now)
        policy = cadence(o.primary_source)
        return cls(
            quality_notice=_quality_notice(o, quality),
            slug=o.slug,
            title=o.title,
            company=CompanySummary.model_validate(o.company) if o.company else None,
            category=o.category,
            source=o.primary_source,
            location=o.location,
            country=o.country,
            is_remote=o.is_remote,
            deadline=o.deadline,
            closed_at=o.closed_at,
            deadline_confidence=o.deadline_confidence,
            posted_at=o.posted_at,
            posted_at_kind=o.posted_at_kind,
            last_seen_at=o.last_seen_at,
            is_hidden=o.is_hidden,
            meta=public_listing_meta(o.meta),
            safety=safety_flag(o),
            status=o.status or "active",
            eligibility=eligibility,
            destination_facts=o.destination_facts,
            last_verified_at=verified,
            freshness=state,
            freshness_reason=reason,
            stale_after_hours=policy.stale_hours,
            target_after_hours=policy.target_hours,
            role_level=RoleLevelSchema.model_validate(
                classify_role_level(o.title, o.category, o.meta, o.slug, quality=quality)
            ),
            description_raw=o.description_raw or "",
            summary=o.summary,
            apply_url=o.apply_url,
            destination=ApplyDestinationSchema.model_validate(
                classify_destination(o.apply_url, o.company.domain if o.company else None)
            ),
            skills=list(o.skills or []),
            reopen_estimate=reopen_estimate,
            is_stale=is_stale,
            first_seen_at=o.first_seen_at,
            corrections=public_corrections(o.meta),
        )


class DreamCompanyItem(BaseModel):
    company: CompanySummary
    roles: list[str]

    @classmethod
    def from_models(
        cls, company: "models.Company", follow: "models.DreamCompany"
    ) -> "DreamCompanyItem":
        return cls(company=CompanySummary.model_validate(company), roles=list(follow.roles or []))


class DreamCompaniesUpdate(BaseModel):
    company_slugs: list[FilterValue] = Field(min_length=1, max_length=20)
    roles: list[Annotated[str, Field(max_length=64)]] = Field(max_length=12)

    @field_validator("roles")
    @classmethod
    def validate_roles(cls, values: list[str]) -> list[str]:
        if any(value not in ROLE_TERMS for value in values):
            raise ValueError("roles must be keys of ROLE_TERMS")
        return sorted(set(values))


class FeedResponse(BaseModel):
    items: list[OpportunityListItem]
    total: int
    open_total: int | None = None
    page: int
    limit: int


class ProgrammeListResponse(BaseModel):
    items: list[ProgrammeListItem]
    total: int
    page: int
    limit: int


class TrendingResponse(BaseModel):
    items: list[OpportunityListItem]


class StatsResponse(BaseModel):
    opportunities: int
    companies: int
    sources: int
    updated_at: datetime | None


class FacetOption(BaseModel):
    value: str
    label: str
    count: int


class FacetsResponse(BaseModel):
    companies: list[str]
    locations: list[str]
    company_counts: list[FacetOption] = []
    location_counts: list[FacetOption] = []
    comp_types: list[FacetOption] = []
    registrations: list[FacetOption] = []
    deadline_within: list[FacetOption] = []
    organiser_types: list[FacetOption] = []
    modes: list[FacetOption] = []
    statuses: list[FacetOption] = []
    programme_categories: list[FacetOption] = []
    programme_fields: list[FacetOption] = []
    programme_organisers: list[FacetOption] = []
    programme_institution_types: list[FacetOption] = []
    programme_statuses: list[FacetOption] = []


class CompanyPage(BaseModel):
    company: CompanySummary
    items: list[OpportunityListItem]
    total: int
    page: int
    limit: int


class SearchResponse(BaseModel):
    items: list[OpportunityListItem]
    total: int
    query: str
    suggestion: str | None = Field(default=None, exclude_if=lambda value: value is None)


class PlanPublic(BaseModel):
    """Public projection of `plans` for the pricing page (Doc handoffs/
    PHASE-2.5-HANDOFF.md sec 3.7) - price_paise/features are read-only
    data here, no gating logic; `can()` remains the single gating seam
    server-side."""

    model_config = ConfigDict(from_attributes=True)

    key: str
    price_paise: int
    billing: str | None
    features: dict


class PlanState(BaseModel):
    key: str
    price_paise: int
    billing: str | None
    features: dict
    status: str
    current_period_end: datetime | None
    cancel_at_period_end: bool = False


class DigestStatus(BaseModel):
    """The reader's latest daily digest outcome (spec N-05)."""

    last_sent_at: datetime | None
    last_sent_count: int
    last_attempt_failed: bool
    last_sent_counts_by_category: dict[str, int] = Field(default_factory=dict)


class DigestChoice(BaseModel):
    """Whether the reader agreed to the digest, and what happens if they never answer."""

    answer: bool | None
    receiving: bool
    answer_by: date | None


class DigestPreview(BaseModel):
    """What the reader's next digest would contain if it went out now."""

    subject: str | None
    html: str | None
    listing_count: int
    hackathon_count: int
    window_start: datetime


class AccountMe(BaseModel):
    email: str | None
    display_name: str | None
    college: str | None
    graduation_year: int | None
    created_at: datetime
    invite_code: str | None
    notification_prefs: dict[str, bool]
    field_profile: dict | None
    skills: list | None
    exposure: dict | None
    resume: dict | None = None
    plan: PlanState
    digest_status: DigestStatus | None = None
    digest_choice: DigestChoice


class AccountUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=512)
    college: str | None = Field(default=None, max_length=512)
    graduation_year: int | None = None
    notification_prefs: dict[str, bool] | None = None
    field_profile: dict | None = None
    skills: list | None = None
    exposure: dict | None = None
    resume: dict | None = None

    @field_validator("display_name", "college")
    @classmethod
    def clean_profile_text(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        max_length = 80 if info.field_name == "display_name" else 120
        if len(normalized) > max_length:
            raise ValueError(f"{info.field_name} must be at most {max_length} characters")
        return normalized

    @field_validator("graduation_year")
    @classmethod
    def validate_graduation_year(cls, value: int | None) -> int | None:
        if value is not None and not 2000 <= value <= 2100:
            raise ValueError("graduation_year must be between 2000 and 2100")
        return value

    @field_validator("notification_prefs", mode="before")
    @classmethod
    def validate_notification_prefs(cls, value):
        if value is None:
            return None
        if not isinstance(value, dict) or any(
            not isinstance(item_value, bool) for item_value in value.values()
        ):
            raise ValueError("notification_prefs values must be bool")
        if not value.keys() <= NOTIFICATION_PREFERENCE_KEYS:
            raise ValueError("Unknown notification preference")
        return value

    @field_validator("field_profile", mode="before")
    @classmethod
    def validate_field_profile(cls, value: object) -> dict[str, object] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("field_profile must be an object")

        stream = value.get("stream")
        if isinstance(stream, str):
            if len(stream) > 512:
                raise ValueError("field_profile.stream is too long")
            stream = stream.strip() or None
            if stream is not None and len(stream) > 64:
                raise ValueError("field_profile.stream must be at most 64 characters")
        elif stream is not None:
            stream = None

        profile: dict[str, object] = validate_eligibility_details(value)
        if not profile or {"stream", "divisions", "interests"} & value.keys():
            profile.update(
                stream=stream,
                divisions=cls._normalize_field_profile_keys(value.get("divisions")),
                interests=cls._normalize_field_profile_keys(value.get("interests")),
            )
        # The browsing country (spec A-09), kept only when the client sent the
        # key: update_account_me carries the stored country forward when it is
        # absent, so an older client saving interests cannot erase it.
        if "country" in value:
            country = value.get("country")
            if isinstance(country, str) and len(country) > 512:
                raise ValueError("field_profile.country is too long")
            country = country.strip().upper() if isinstance(country, str) else ""
            profile["country"] = country if re.fullmatch(r"[A-Z]{2}", country) else None
        return profile

    @staticmethod
    def _normalize_field_profile_keys(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        if len(value) > 500:
            raise ValueError("field_profile lists must have at most 500 entries")

        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                continue
            if len(item) > 512:
                raise ValueError("field_profile key is too long")
            key = item.strip()
            if not key:
                continue
            if len(key) > 64:
                raise ValueError("field_profile keys must be at most 64 characters")
            if key in seen:
                continue
            seen.add(key)
            normalized.append(key)
            if len(normalized) == 64:
                break

        return normalized

    @field_validator("skills", mode="before")
    @classmethod
    def validate_skills(cls, value: object) -> list[dict[str, str]] | None:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError("skills must be a list")
        if len(value) > 500:
            raise ValueError("skills must have at most 500 entries")

        normalized: list[dict[str, str]] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str):
                continue
            if len(name) > 512:
                raise ValueError("skill name is too long")
            name = name.strip()
            if not 1 <= len(name) <= 80:
                continue

            source = item.get("source", "manual")
            if not isinstance(source, str) or source not in {"resume", "manual"}:
                continue

            normalized.append({"name": name, "source": source})
            if len(normalized) == 100:
                break

        return normalized

    @field_validator("exposure", mode="before")
    @classmethod
    def validate_exposure(cls, value: object) -> dict[str, str | None] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("exposure must be an object")

        return {
            "experience": cls._normalize_exposure_text(value.get("experience")),
            "notes": cls._normalize_exposure_text(value.get("notes")),
        }

    @staticmethod
    def _normalize_exposure_text(value: object) -> str | None:
        if not isinstance(value, str):
            return None

        if len(value) > 4_000:
            raise ValueError("exposure text is too long")
        normalized = value.strip()
        if len(normalized) > 2_000:
            raise ValueError("exposure text must be at most 2000 characters")
        return normalized or None


class WaitlistSignupRequest(BaseModel):
    email: str = Field(max_length=254)


class WaitlistSignupResponse(BaseModel):
    ok: bool = True


class BugReportRequest(BaseModel):
    category: str = Field(max_length=40)
    message: str = Field(max_length=4_000)
    opportunity_slug: str | None = Field(default=None, max_length=300)
    page_url: str | None = Field(default=None, max_length=2_000)
    contact_email: str | None = Field(default=None, max_length=254)


class BugReportResponse(BaseModel):
    ok: bool = True
    reference: str


class ReportStatusResponse(BaseModel):
    reference: str
    category: str
    status: str
    created_at: datetime
    triaged_at: datetime | None
    resolved_at: datetime | None
    resolution: str | None
    resolution_note: str | None
    listing_slug: str | None
    listing_title: str | None
