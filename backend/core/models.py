"""SQLAlchemy models — Phase-1 subset of the canonical schema (docs/03-data-architecture.md).

Migrations (Alembic) are the schema contract (Doc 08 sec 2). This module is the
ORM mirror of that contract; do not let the two drift apart.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
    event,
    inspect,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB, TSVECTOR, UUID
from sqlalchemy.engine import Connection
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


from core.report_receipts import new_reference


class Base(DeclarativeBase):
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict: JSONB,
    }


class Source(Base):
    """A crawlable platform/site (Doc 03 3.1, Doc 04)."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(Text)
    crawl_tier: Mapped[int | None] = mapped_column(SmallInteger)
    adapter_key: Mapped[str | None] = mapped_column(Text)
    robots_policy: Mapped[str] = mapped_column(Text, server_default="respect")
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    legal_status: Mapped[str] = mapped_column(Text, server_default="ok")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Company(Base):
    """Normalized canonical company (Doc 03 3.2). ats_board_id is DATA, never hardcoded (Doc 04 sec 11)."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    name_normalized: Mapped[str | None] = mapped_column(Text)
    domain: Mapped[str | None] = mapped_column(Text)
    ats_type: Mapped[str | None] = mapped_column(Text)
    ats_board_id: Mapped[str | None] = mapped_column(Text)
    logo_url: Mapped[str | None] = mapped_column(Text)
    logo_status: Mapped[str | None] = mapped_column(Text)
    logo_source: Mapped[str | None] = mapped_column(Text)
    logo_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    logo_hint_url: Mapped[str | None] = mapped_column(Text)
    logo_evidence: Mapped[dict | None] = mapped_column(JSONB)
    global_rank: Mapped[int | None] = mapped_column(Integer)
    prestige_rank: Mapped[int | None] = mapped_column(Integer)
    is_dream_eligible: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    opportunities: Mapped[list["Opportunity"]] = relationship(back_populates="company")

    __table_args__ = (
        Index(
            "ix_companies_name_normalized_trgm",
            "name_normalized",
            postgresql_using="gin",
            postgresql_ops={"name_normalized": "gin_trgm_ops"},
        ),
        Index(
            "ix_companies_domain_unique",
            "domain",
            unique=True,
            postgresql_where=text("domain IS NOT NULL"),
        ),
        Index("ix_companies_global_rank", "global_rank"),
        Index("ix_companies_prestige_rank", "prestige_rank"),
    )


class RawListing(Base):
    """Exactly what we crawled — audit + dedup evidence, never overwritten (Doc 03 3.3)."""

    __tablename__ = "raw_listings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict | None] = mapped_column()
    crawled_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    processed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    opportunity_id: Mapped[int | None] = mapped_column(ForeignKey("opportunities.id"))

    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_raw_listings_source_external"),
        Index(
            "ix_raw_listings_unprocessed", "processed", postgresql_where=text("processed = false")
        ),
    )


class Opportunity(Base):
    """THE canonical, user-facing record — one row per real opportunity (Doc 03 3.4)."""

    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    title_normalized: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    skills: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    primary_source: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(String(2))
    is_remote: Mapped[bool | None] = mapped_column(Boolean)
    description_raw: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    apply_url: Mapped[str] = mapped_column(Text, nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column()
    posted_at_kind: Mapped[str | None] = mapped_column(Text)
    deadline: Mapped[datetime | None] = mapped_column()
    closed_at: Mapped[datetime | None] = mapped_column()
    meta: Mapped[dict | None] = mapped_column(JSONB)
    eligibility_facts: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    destination_facts: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    listing_quality: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    # Both are maintained by the role-rank trigger; omitted from ORM INSERT/UPDATE values.
    listing_conflict: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), server_onupdate=FetchedValue()
    )
    role_rank: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True, server_default=FetchedValue(), server_onupdate=FetchedValue()
    )
    deadline_confidence: Mapped[str] = mapped_column(Text, server_default="unknown")
    is_hidden: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    status: Mapped[str] = mapped_column(Text, server_default="active")
    first_seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    last_seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    # Populated by a DB trigger (title + company + summary + description), not the ORM. See migration.
    search_tsv: Mapped[str | None] = mapped_column(TSVECTOR, deferred=True)
    # The title and company part of search_tsv, small enough to read for every match.
    heading_tsv: Mapped[str | None] = mapped_column(TSVECTOR, deferred=True)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536))
    embedding_model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    company: Mapped["Company | None"] = relationship(back_populates="opportunities")

    __table_args__ = (
        CheckConstraint(
            "posted_at_kind IN ('published', 'updated', 'first_seen', 'unknown')",
            name="ck_opportunities_posted_at_kind",
        ),
        Index("ix_opportunities_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_opportunities_title_simple",
            text("to_tsvector('simple', title)"),
            postgresql_using="gin",
        ),
        Index(
            "ix_opportunities_searchable",
            "category",
            "id",
            postgresql_where=text("""
                status = 'active'
                AND CAST((meta ->> 'eligible_experienced_only') AS BOOLEAN) IS NOT true
                AND CASE WHEN (jsonb_typeof(meta['eligibility']) = 'array')
                    THEN jsonb_array_length(meta['eligibility']) = 1
                        AND (meta['eligibility'] @> '["School Students"]'::jsonb)
                    ELSE false END IS NOT true
            """),
        ),
        Index("ix_opportunities_skills", "skills", postgresql_using="gin"),
        Index(
            "ix_opportunities_title_normalized_trgm",
            "title_normalized",
            postgresql_using="gin",
            postgresql_ops={"title_normalized": "gin_trgm_ops"},
        ),
        Index(
            "ix_opportunities_active_deadline",
            "status",
            "deadline",
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "ix_opportunities_company_active",
            "company_id",
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_opportunities_primary_source", "primary_source"),
        Index("ix_opportunities_country", "country"),
    )


class GoogleIndexingNotification(Base):
    """A successfully published Google Indexing API notification."""

    __tablename__ = "google_indexing_notifications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        nullable=False,
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    notified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    __table_args__ = (
        CheckConstraint(
            "reason IN ('opened', 'closed')",
            name="ck_google_indexing_notifications_reason",
        ),
        UniqueConstraint(
            "opportunity_id",
            "reason",
            name="uq_google_indexing_notifications_opportunity_reason",
        ),
    )


class TelegramPost(Base):
    """A listing included in a successfully sent Telegram channel post."""

    __tablename__ = "telegram_posts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class OpportunityViewCount(Base):
    """Hot cumulative view counters kept off the wide opportunities row."""

    __tablename__ = "opportunity_view_counts"

    opportunity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        primary_key=True,
    )
    views: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class FunnelDaily(Base):
    """Daily totals without individual event records."""

    __tablename__ = "funnel_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    event: Mapped[str] = mapped_column(Text, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


class OpportunityActionCount(Base):
    """Anonymous daily action totals kept off the opportunities row."""

    __tablename__ = "opportunity_action_counts"

    opportunity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        primary_key=True,
    )
    action: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class Programme(Base):
    """Stable authored registry entry for a recurring annual programme."""

    __tablename__ = "programmes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    organiser: Mapped[str] = mapped_column(Text, nullable=False)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    company: Mapped["Company | None"] = relationship()
    category: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    eligibility: Mapped[str | None] = mapped_column(Text)
    typical_window: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(String(2))
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    editions: Mapped[list["ProgrammeEdition"]] = relationship(
        back_populates="programme", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint(
            "category in ("
            "'research_internship', 'fellowship', 'government_internship', "
            "'open_source', 'international_research', 'corporate_research', "
            "'recurring_competition', 'scholarship', 'conference', 'early_career', 'government_exam'"
            ")",
            name="ck_programmes_category",
        ),
    )


class ProgrammeEdition(Base):
    """A single annual edition of a recurring programme, verified separately."""

    __tablename__ = "programme_editions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    programme_id: Mapped[int] = mapped_column(
        ForeignKey("programmes.id", ondelete="CASCADE"), nullable=False
    )
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'expected'"))
    opens_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closes_precision: Mapped[str | None] = mapped_column(Text)
    closes_timezone: Mapped[str | None] = mapped_column(Text)
    closes_source_text: Mapped[str | None] = mapped_column(Text)
    calendar_evidence: Mapped[dict | None] = mapped_column(JSONB)
    source_url: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)

    programme: Mapped["Programme"] = relationship(back_populates="editions")

    __table_args__ = (
        CheckConstraint(
            "status in ('expected', 'announced', 'open', 'closed', 'discontinued')",
            name="ck_programme_editions_status",
        ),
        CheckConstraint(
            "closes_precision IN ('minute', 'day', 'month', 'unknown')",
            name="ck_programme_editions_closes_precision",
        ),
        UniqueConstraint("programme_id", "year", name="uq_programme_editions_programme_year"),
        Index("ix_programme_editions_status_closes_at", "status", "closes_at"),
    )


class OpportunitySource(Base):
    """Every place a canonical opportunity was found — dedup provenance (Doc 03 3.5)."""

    __tablename__ = "opportunity_sources"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id"), nullable=False)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    raw_listing_id: Mapped[int | None] = mapped_column(ForeignKey("raw_listings.id"))
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint(
            "opportunity_id", "source_id", "source_url", name="uq_opportunity_sources"
        ),
    )


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(Text)


class OpportunityTag(Base):
    __tablename__ = "opportunity_tags"

    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id"), primary_key=True)


class User(Base):
    """Mirrors Supabase Auth users (id matches auth.users.id once Auth is wired in Step 8)."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    email: Mapped[str | None] = mapped_column(CITEXT, unique=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deletion_pending: Mapped[list | None] = mapped_column(JSONB)
    invite_code: Mapped[str | None] = mapped_column(Text, unique=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    college: Mapped[str | None] = mapped_column(Text)
    graduation_year: Mapped[int | None] = mapped_column(SmallInteger)
    notification_prefs: Mapped[dict | None] = mapped_column()
    field_profile: Mapped[dict | None] = mapped_column(JSONB)
    skills: Mapped[list | None] = mapped_column(JSONB)
    exposure: Mapped[dict | None] = mapped_column(JSONB)
    resume: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime | None] = mapped_column(server_default=text("now()"))
    referred_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )


class Bookmark(Base):
    __tablename__ = "bookmarks"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True
    )
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id"), primary_key=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'saved'"))
    note: Mapped[str | None] = mapped_column(Text)
    status_date: Mapped[date | None] = mapped_column(Date)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SavedSearch(Base):
    """A user's reusable feed-filter state; alert delivery is added separately."""

    __tablename__ = "saved_searches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict] = mapped_column(JSONB, nullable=False)
    alerts_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    last_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (Index("ix_saved_searches_user_created_at", "user_id", "created_at"),)


class ProgrammeWatch(Base):
    """A user's calendar watch and the last observed window signature."""

    __tablename__ = "programme_watches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    programme_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("programmes.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    notified_signature: Mapped[str | None] = mapped_column(Text)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    programme: Mapped["Programme"] = relationship()

    __table_args__ = (
        UniqueConstraint("user_id", "programme_id", name="uq_programme_watches_user_programme"),
        Index("ix_programme_watches_programme_id", "programme_id"),
    )


class PreparationItem(Base):
    """A reader's own task, or their tick, note and date on a source task (N06)."""

    __tablename__ = "preparation_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    programme_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("programmes.id", ondelete="CASCADE"), nullable=False
    )
    edition_year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Null for the reader's own task. Source text itself is always read live.
    source_key: Mapped[str | None] = mapped_column(Text)
    # The reader's words, or the source label as last seen (shown once it is withdrawn).
    title: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    due_on: Mapped[date | None] = mapped_column(Date)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_source_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    programme: Mapped["Programme"] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "programme_id",
            "edition_year",
            "source_key",
            name="uq_preparation_items_source_task",
        ),
        Index("ix_preparation_items_programme_id", "programme_id"),
    )


class CalendarFeed(Base):
    """A reader's private calendar link. Only the token's hash is ever stored."""

    __tablename__ = "calendar_feeds"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (UniqueConstraint("token_hash", name="uq_calendar_feeds_token_hash"),)


class Plan(Base):
    """The single source of feature gating (Doc 03 sec 4.1, Doc 08 sec 1:
    'MUST drive plan gating from plans.features via a single can(user,
    feature) helper'). Prices are stored in paise (integer), never a
    float, to avoid rounding errors (Doc 06 sec 1)."""

    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    billing: Mapped[str | None] = mapped_column(Text)
    features: Mapped[dict] = mapped_column(nullable=False)
    # Populated once the matching Razorpay-side Plan object exists
    # (scripts/setup_razorpay_plans.py) - null for the free plan, which
    # never goes through Razorpay at all.
    razorpay_plan_id: Mapped[str | None] = mapped_column(Text)


class Subscription(Base):
    """A user's subscription to a plan (Doc 03 sec 4.1). status mirrors
    Razorpay's subscription lifecycle: 'active'|'past_due'|'canceled'|
    'trialing' - updated only by the Razorpay webhook handler
    (api/payments.py), never guessed client-side."""

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    plan_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("plans.id"), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    razorpay_sub_id: Mapped[str | None] = mapped_column(Text, unique=True)
    current_period_end: Mapped[datetime | None] = mapped_column()
    # Newest applied webhook time, to ignore out-of-order deliveries.
    last_webhook_event_at: Mapped[datetime | None] = mapped_column()
    cancel_at_period_end: Mapped[bool] = mapped_column(server_default=text("false"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (Index("ix_subscriptions_user_status", "user_id", "status"),)


class SubscriptionUpgrade(Base):
    """An auditable one-time payment record for a subscription plan change."""

    __tablename__ = "subscription_upgrades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    subscription_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("subscriptions.id"), nullable=False
    )
    from_plan_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("plans.id"), nullable=False)
    to_plan_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("plans.id"), nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'same_period_upgrade'")
    )
    razorpay_order_id: Mapped[str | None] = mapped_column(Text, unique=True)
    razorpay_payment_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class DreamCompany(Base):
    """A user's tracked company for instant alerts (Doc 03 sec 4.2),
    limited per plan via plans.features.dream_companies_limit + can()."""

    __tablename__ = "dream_companies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), nullable=False)
    roles: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint("user_id", "company_id", name="uq_dream_companies_user_company"),
    )


class Notification(Base):
    """Log + dedup of every notification sent (Doc 03 sec 4.3) - the
    (user_id, type, sent_at) index backs both frequency caps (has this
    user already gotten a digest today?) and suppression (has this exact
    user+opportunity instant alert already gone out?)."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    opportunity_id: Mapped[int | None] = mapped_column(ForeignKey("opportunities.id"))
    channel: Mapped[str] = mapped_column(Text, server_default="email")
    status: Mapped[str] = mapped_column(Text, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column()
    read_at: Mapped[datetime | None] = mapped_column()
    meta: Mapped[dict | None] = mapped_column()

    outbox_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("email_outbox.id", ondelete="CASCADE"), index=True
    )

    __table_args__ = (Index("ix_notifications_user_type_sent", "user_id", "type", "sent_at"),)


class EmailOutbox(Base):
    """One immutable email intent. Payloads stay private in Postgres, never in logs."""

    __tablename__ = "email_outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), index=True
    )
    recipient: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(Text, unique=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    effects: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(Text, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column()
    lease_token: Mapped[str | None] = mapped_column(Text)
    uncertain_since: Mapped[datetime | None] = mapped_column()
    last_code: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(Text)
    retryable: Mapped[bool] = mapped_column(Boolean, default=True)
    provider_id: Mapped[str | None] = mapped_column(Text, unique=True)
    delivery_status: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column()
    sent_at: Mapped[datetime | None] = mapped_column()

    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','sending','sent','failed','dead','suppressed')",
            name="ck_email_outbox_status",
        ),
        Index("ix_email_outbox_due", "status", "next_attempt_at"),
        Index("ix_email_outbox_created", "created_at"),
    )


class EmailAttempt(Base):
    __tablename__ = "email_attempts"

    outbox_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("email_outbox.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(index=True)
    finished_at: Mapped[datetime | None] = mapped_column()
    outcome: Mapped[str] = mapped_column(Text, default="sending")
    vendor_code: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)


class EmailSuppression(Base):
    __tablename__ = "email_suppressions"

    address: Mapped[str] = mapped_column(Text, primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column()


class EmailBudgetDay(Base):
    """PII-free quota reservations survive account/payload deletion."""

    __tablename__ = "email_budget_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    used: Mapped[int] = mapped_column(Integer)


class EmailWebhookEvent(Base):
    """Minimal verified receipt; retain no webhook bodies or recipient lists."""

    __tablename__ = "email_webhook_events"

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    provider_id: Mapped[str] = mapped_column(Text, index=True)
    event_type: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column()


class AiUsage(Base):
    """One row per generation or embedding call, including local stub calls."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    feature: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    est_cost: Mapped[float] = mapped_column(Float, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ResumeProfile(Base):
    """A cached resume embedding; matching itself never calls a generation model."""

    __tablename__ = "resume_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(1536), nullable=False)
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint("user_id", "version", name="uq_resume_profiles_user_version"),
    )


class CrawlRun(Base):
    """Operational observability for every crawl (Doc 03 5.1, Doc 04 sec 7)."""

    __tablename__ = "crawl_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    tier: Mapped[int | None] = mapped_column(SmallInteger)
    started_at: Mapped[datetime | None] = mapped_column()
    finished_at: Mapped[datetime | None] = mapped_column()
    status: Mapped[str | None] = mapped_column(Text)
    listings_found: Mapped[int | None] = mapped_column(Integer)
    new_opps: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[int | None] = mapped_column(Integer)
    log: Mapped[dict | None] = mapped_column()


class CrawlJob(Base):
    """Postgres-as-queue for the crawl runner; claimed via SELECT ... FOR UPDATE SKIP LOCKED (Doc 03 5.1)."""

    __tablename__ = "crawl_jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), nullable=False)
    scheduled_for: Mapped[datetime | None] = mapped_column()
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    claimed_at: Mapped[datetime | None] = mapped_column()
    locked_by: Mapped[str | None] = mapped_column(Text)


class SourceState(Base):
    """Change-detection hashes — gates downstream parse/dedup/enrich (Doc 03 5.2, Doc 04 sec 6)."""

    __tablename__ = "source_state"

    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), primary_key=True)
    page_key: Mapped[str] = mapped_column(Text, primary_key=True)
    last_content_hash: Mapped[str | None] = mapped_column(Text)
    last_crawled_at: Mapped[datetime | None] = mapped_column()


class BugReport(Base):
    """A visitor-submitted issue report, optionally tied to a user and opportunity."""

    __tablename__ = "bug_reports"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    reference: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=new_reference,
        server_default=text(
            "'R-' || translate(upper(substr(gen_random_uuid()::text, 1, 6)), '01', 'GH')"
        ),
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    opportunity_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("opportunities.id", ondelete="SET NULL")
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    page_url: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'open'"),
    )
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    triaged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(Text)
    resolution_note: Mapped[str | None] = mapped_column(Text)
    correction: Mapped[list | None] = mapped_column(JSONB)

    __table_args__ = (
        Index("ix_bug_reports_status_created_at", "status", "created_at"),
        UniqueConstraint("reference", name="uq_bug_reports_reference"),
    )


@event.listens_for(Opportunity, "before_insert")
@event.listens_for(Opportunity, "before_update")
def _refresh_eligibility_facts(mapper, connection, target: Opportunity) -> None:
    """One write seam for all ORM ingest paths; liveness-only writes stay cheap."""
    state = inspect(target)
    if state.pending or any(
        state.attrs[name].history.has_changes()
        for name in ("title", "description_raw", "meta", "location", "is_remote")
    ):
        from core.eligibility_facts import extract_eligibility_facts

        target.eligibility_facts = extract_eligibility_facts(
            target.title,
            target.description_raw,
            target.meta,
            location=target.location,
            is_remote=target.is_remote,
        )


@event.listens_for(Opportunity, "before_insert")
@event.listens_for(Opportunity, "before_update")
def _refresh_destination_facts(mapper, connection, target: Opportunity) -> None:
    """Cover ingest and founder ORM updates, without per-row company queries."""
    state = inspect(target)
    if not (
        state.pending
        or any(
            state.attrs[name].history.has_changes()
            for name in ("apply_url", "company_id", "primary_source")
        )
    ):
        return
    refresh_destination_for_opportunity(connection, target)


def refresh_destination_for_opportunity(connection: Connection, target: Opportunity) -> None:
    """Lazy ingest refresh; metadata-only ORM writes never enter this function."""
    from datetime import timezone

    from core.destination_facts import refresh_destination_facts
    from sqlalchemy.orm.attributes import NO_VALUE

    # Prefer loaded company evidence: an ORM company edit in this same transaction
    # must supersede the transaction cache without any listener or child-row lock.
    evidence = None
    session = inspect(target).session
    if target.company_id and session is not None:
        company = session.identity_map.get(
            inspect(Company).identity_key_from_primary_key((target.company_id,))
        )
        if company is not None:
            loaded = tuple(
                inspect(company).attrs[name].loaded_value
                for name in ("domain", "ats_type", "ats_board_id")
            )
            if all(value is not NO_VALUE for value in loaded):
                evidence = loaded

    # One lookup per company/transaction (board ingest), not one per listing.
    transaction = connection.get_transaction()
    cache = connection.info.get("destination_companies")
    if cache is None or cache[0] is not transaction:
        cache = (transaction, {})
        connection.info["destination_companies"] = cache
    if evidence is None and target.company_id and target.company_id not in cache[1]:
        cache[1][target.company_id] = connection.execute(
            Company.__table__.select()
            .with_only_columns(Company.domain, Company.ats_type, Company.ats_board_id)
            .where(Company.id == target.company_id)
        ).first()
    if evidence is None:
        evidence = cache[1].get(target.company_id)
    domain, ats_type, board_id = evidence if evidence is not None else (None, None, None)
    facts = refresh_destination_facts(
        target.apply_url,
        target.destination_facts,
        computed_at=datetime.now(timezone.utc).isoformat(),
        source=target.primary_source,
        company_id=target.company_id,
        company_domain=domain,
        ats_type=ats_type,
        ats_board_id=board_id,
    )
    if facts != target.destination_facts:
        target.destination_facts = facts


def refresh_campus_for_opportunity(target: Opportunity) -> bool:
    """Fill campus evidence on a legacy row without rewriting unrelated facts."""
    from core.eligibility_facts import campus_restriction, extract_eligibility_facts

    facts = dict(target.eligibility_facts or {})
    campus = campus_restriction(target.title, target.description_raw)
    if campus == facts.get("campuses"):
        return False
    if campus:
        if not facts:
            facts = extract_eligibility_facts(
                target.title,
                target.description_raw,
                target.meta,
                location=target.location,
                is_remote=target.is_remote,
            )
        facts["campuses"] = campus
    else:
        facts.pop("campuses", None)
    target.eligibility_facts = facts
    return True


def refresh_listing_quality_for_opportunity(target: Opportunity) -> bool:
    from core.listing_quality import derive_listing_quality

    quality = derive_listing_quality(target)
    if quality == target.listing_quality:
        return False
    target.listing_quality = quality
    return True


@event.listens_for(Opportunity, "before_insert")
@event.listens_for(Opportunity, "before_update")
def _refresh_listing_quality(mapper, connection, target: Opportunity) -> None:
    state = inspect(target)
    if state.pending or any(
        state.attrs[name].history.has_changes()
        for name in (
            "title",
            "category",
            "description_raw",
            "meta",
            "posted_at",
            "posted_at_kind",
            "first_seen_at",
            "deadline",
            "apply_url",
            "destination_facts",
        )
    ):
        refresh_listing_quality_for_opportunity(target)
