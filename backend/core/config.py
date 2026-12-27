"""Process settings read from environment variables (and ``backend/.env``
locally). Every secret and tunable comes through ``get_settings()``; nothing
is hard-coded (Doc 08 sec 2).
"""

import logging
from functools import lru_cache
from typing import Literal

from pydantic import Field, PrivateAttr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)
CLOUDFLARE_GROUPS = {"alerts", "account", "digest"}


class Settings(BaseSettings):
    """Env-based settings. Never hardcode secrets (Doc 08 §2)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = "development"
    database_url: str = ""
    # Optional pool-mode override. Transaction mode is auto-detected from a
    # Supabase :6543 URL; setting this to "transaction" forces transaction
    # mode even on another port. The default "session" means "auto/session".
    db_pool_mode: str = "session"
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_key: str = ""
    cors_origins: str = "http://localhost:3000"
    # Public site base for links in outbound email. Must match the frontend's
    # canonical SITE_URL (app/layout.tsx) exactly - the apex redirects to www,
    # so a non-www link would cost every email click an extra hop.
    site_url: str = "https://www.aspirova.org"
    google_indexing_sa_json: str = ""
    indexing_daily_budget: int = 190
    telegram_bot_token: str = ""
    telegram_channel_id: str = ""
    # Early closures catalogue-wide within 24 hours either side of a listing's closure.
    saved_closure_notice_breaker: int = 1500
    # Where the API itself is reachable. Needed for one-click unsubscribe, whose
    # URL Gmail POSTs to directly - that endpoint is on the API, not the site.
    api_base_url: str = "https://aspirova-api.onrender.com"
    # Founder scripts load these from backend/.env; Actions supplies the same
    # values through its existing environment secrets.
    revalidate_url: str = ""
    revalidate_secret: str = ""
    # Signs unsubscribe tokens. GitHub Actions and Render must use the same
    # value; DATABASE_URL is only a warned compatibility fallback because URL
    # differences and database migrations invalidate every outstanding link.
    unsubscribe_secret: str = ""

    # AI providers (Doc 05, Doc handoffs/PHASE-3-HANDOFF.md Part 1).
    # Blank keys select the deterministic local stub: no network call, no
    # spend, and no hard failure. Model/runtime controls stay env-driven.
    ai_features_enabled: bool = False
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    ai_generation_model: str = "claude-haiku-4-5"
    ai_embedding_model: str = "text-embedding-3-small"
    ai_embedding_dim: int = 1536
    ai_max_output_tokens: int = 512
    ai_daily_usd_cap: float = 0.45
    ai_generation_input_usd_per_mtok: float = 1.0
    ai_generation_output_usd_per_mtok: float = 5.0
    ai_embedding_input_usd_per_mtok: float = 0.02

    # The Render deployment has one web process, so memory is the no-Redis-cost
    # default. Switch to Redis before scaling to multiple API instances.
    rate_limit_backend: Literal["memory", "redis"] = "memory"

    # Upstash Redis REST API (persistent read cache + optional multi-instance
    # rate limiting - Doc handoffs/PHASE-2-HANDOFF.md sec 11). Blank means the
    # cache and explicit Redis limiter callers fail open, never error.
    upstash_redis_rest_url: str = ""
    upstash_redis_rest_token: str = ""
    redis_timeout_seconds: float = 0.75

    # Subscription grace, limits/TTL are config, not code (sec 11.4) -
    # Sonnet may retune these, but they must stay env-driven.
    subscription_grace_days: int = 3
    rate_limit_ip_feed_search_per_minute: int = 60
    rate_limit_ip_opportunity_per_minute: int = 120
    rate_limit_user_bookmark_write_per_minute: int = 30
    rate_limit_user_dream_company_write_per_minute: int = 30
    rate_limit_user_saved_search_write_per_minute: int = 20
    rate_limit_user_programme_watch_write_per_minute: int = 30
    rate_limit_user_career_planning_write_per_minute: int = 60
    rate_limit_user_copilot_per_day: int = 20
    rate_limit_ip_waitlist_per_minute: int = 5
    rate_limit_ip_report_per_minute: int = 5
    rate_limit_ip_csp_report_per_minute: int = 30
    rate_limit_ip_view_per_minute: int = 60
    # Everything without its own bucket. Generous because a campus or a mobile
    # carrier can put many readers behind one address.
    rate_limit_ip_default_per_minute: int = 300
    # Pages our own site renders, all visitors together. Twice what the site's
    # firewall lets one address load (200 per 10 s), so one visitor at that
    # ceiling still leaves room for everyone else.
    rate_limit_own_site_per_minute: int = 2400
    # The Cloudflare zone that owns the site's Worker (its CF-Worker header).
    site_worker_zone: str = "aspirova.org"
    # Resume PDFs go straight to storage; the largest real body here is resume text.
    max_request_body_bytes: int = 1_048_576
    # The crawler runs once daily, so 15-minute feed/search staleness and
    # 6-hour sitemap/facet staleness are inside the real data change cadence.
    read_cache_ttl_seconds: int = 900
    long_cache_ttl_seconds: int = 21600
    stats_cache_ttl_seconds: int = 900
    copilot_cache_ttl_seconds: int = 3600

    # L2 (Upstash) for the public read cache is off by default: the service
    # runs one instance and L1 has the same visibility. Turn it on with
    # READ_CACHE_L2_ENABLED=true only for a multi-instance deployment, and
    # re-check Upstash's monthly quota first.
    read_cache_l2_enabled: bool = False

    # In-process (L1) read cache. Render runs ONE instance with no
    # autoscaling, so a process-local entry is as visible as a shared Redis
    # one and costs no Upstash command - the same reasoning that makes the
    # in-process rate limiter the default. Bounded by BOTH total bytes and
    # per-entry bytes: the sitemap response is ~1.7MB and the Starter
    # instance has 512MB, so an unbounded map would be a memory leak.
    l1_cache_enabled: bool = True
    l1_cache_max_bytes: int = 33_554_432  # 32 MiB
    l1_cache_max_entry_bytes: int = 2_097_152  # 2 MiB

    # Independent nightly backup (Doc 03 sec 8/9) - S3-compatible object
    # storage, so this works unchanged against either Cloudflare R2 or
    # Backblaze B2 (the user's choice, Doc handoffs/PHASE-2-HANDOFF.md sec
    # 10); just point the endpoint at whichever one is created. Blank =
    # not configured yet.
    backup_s3_endpoint_url: str = ""
    backup_s3_access_key_id: str = ""
    backup_s3_secret_access_key: str = ""
    backup_s3_bucket: str = ""
    # Independent logo bucket and public base URL.
    logo_s3_endpoint_url: str = ""
    logo_s3_access_key_id: str = ""
    logo_s3_secret_access_key: str = ""
    logo_s3_bucket: str = ""
    logo_public_base_url: str = ""
    # Supabase session-pooler URL used only by the nightly Auth backup.
    supabase_db_url: str = ""

    # Razorpay (Doc 02 sec 3.9, Doc handoffs/PHASE-2-HANDOFF.md sec 6) -
    # test-mode keys first (Doc handoffs/PHASE-2-HANDOFF.md sec 2: "never
    # auto-charge or auto-create live billing"). Blank = payments routes
    # fail closed with a clear error, never silently accept a checkout.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    # Resend (Doc 02 sec 3.6, Doc handoffs/PHASE-2-HANDOFF.md sec 5) -
    # sending domain needs SPF/DKIM/DMARC verified in the Resend dashboard
    # first (Doc handoffs/PHASE-2-HANDOFF.md sec 10, manual prerequisite).
    # Blank = the notification worker logs + records a 'failed' row per
    # skipped send instead of silently no-oping, so gaps are visible.
    resend_api_key: str = ""
    resend_from_email: str = ""
    resend_from_name: str = "Aspirova"
    cloudflare_email_account_id: str = ""
    cloudflare_email_api_token: str = ""
    cloudflare_email_queue_id: str = ""
    email_from_address: str = ""
    email_from_name: str = ""
    email_digest_from_address: str = ""
    email_cloudflare_groups: str = ""
    _unknown_cloudflare_groups: tuple[str, ...] = PrivateAttr(default=())
    # Free-plan application cap; leave headroom for external Auth SMTP.
    email_daily_budget: int = Field(default=85, ge=0)
    email_digest_reserve: int = Field(default=10, ge=0)
    email_alert_reserve: int = Field(default=3, ge=0)
    email_max_attempts: int = Field(default=6, ge=1)
    email_lease_seconds: int = Field(default=300, ge=60)
    resend_webhook_secret: str = ""
    delivery_admin_token: str = ""

    # Pricing-page waitlist (Doc handoffs/PHASE-2.5-HANDOFF.md sec 3.7) -
    # the honest Razorpay dummy: no checkout, just a founder notification
    # via the existing Resend seam. Blank = signups are accepted (still
    # return ok to the visitor - never surface an internal delivery gap on
    # a public marketing page) but logged instead of emailed.
    waitlist_notify_email: str = ""

    @model_validator(mode="after")
    def validate_cloudflare_groups(self) -> "Settings":
        groups = {part.strip() for part in self.email_cloudflare_groups.split(",") if part.strip()}
        self._unknown_cloudflare_groups = tuple(sorted(groups - CLOUDFLARE_GROUPS))
        if self._unknown_cloudflare_groups:
            logger.error(
                "Ignoring unknown EMAIL_CLOUDFLARE_GROUPS names: %r",
                self._unknown_cloudflare_groups,
            )
        self.email_cloudflare_groups = ",".join(sorted(groups & CLOUDFLARE_GROUPS))
        return self

    @property
    def unknown_cloudflare_groups(self) -> tuple[str, ...]:
        return self._unknown_cloudflare_groups

    @field_validator(
        "email_daily_budget",
        "email_digest_reserve",
        "email_alert_reserve",
        "email_max_attempts",
        "email_lease_seconds",
        mode="before",
    )
    @classmethod
    def parse_email_number(cls, value, info: ValidationInfo):
        if isinstance(value, str):
            value = value.strip()
        return cls.model_fields[info.field_name].default if value == "" else value

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
