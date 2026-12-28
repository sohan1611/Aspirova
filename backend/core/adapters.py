"""SourceAdapter contract — every crawl source plugs into this, and only this
(Doc 02 sec 3.3, Doc 04 sec 3). Adding a source = adding an adapter; the
ingestion pipeline never changes.
"""

from datetime import datetime
from typing import Iterable, Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from core.destination_facts import public_host
from core.posting_dates import PostedAtKind
from core.textclean import link_text, storable, without_pictures

# Far above any real listing. Postgres refuses to index a longer text, and one
# refused listing would leave its whole source marked incomplete.
MAX_DESCRIPTION_CHARS = 100_000
MAX_NAME_CHARS = 500


class RawListing(BaseModel):
    """Exactly what we fetched from a source, before any interpretation."""

    source_slug: str
    external_id: str | None
    source_url: str
    content_hash: str
    raw_payload: dict

    @model_validator(mode="after")
    def _payload_can_be_stored(self) -> "RawListing":
        self.external_id = storable(self.external_id)
        self.source_url = link_text(storable(self.source_url))
        self.raw_payload = storable(self.raw_payload)
        return self


class NormalizedListing(BaseModel):
    """What an adapter extracts from a RawListing. Becomes a canonical
    Opportunity only after dedup (Doc 04 sec 9) - this is pre-dedup."""

    source_slug: str
    external_id: str | None
    source_url: str
    title: str
    company_name: str
    company_domain: str | None = None
    company_logo_url: str | None = None
    location: str | None = None
    country: str | None = None
    is_remote: bool | None = None
    category: str | None = None
    description_raw: str
    apply_url: str
    posted_at: datetime | None = None
    posted_at_kind: PostedAtKind | None = None
    source_posted_at: object = Field(default=None, exclude=True)
    deadline: datetime | None = None
    meta: dict | None = None
    deadline_confidence: Literal["explicit", "inferred", "unknown"] = "unknown"

    @model_validator(mode="after")
    def _apply_url_is_a_web_link(self) -> "NormalizedListing":
        """Only an absolute http(s) Apply link may reach the site (SEC-03).

        A `javascript:`, `data:`, relative or malformed apply_url falls back to
        the listing's own source page when that one is a real web link. The
        listing is still ingested, so no crawl batch is rolled back and a
        full-inventory source does not read the listing as absent.
        """
        self.apply_url = link_text(storable(self.apply_url))
        self.source_url = link_text(storable(self.source_url))
        if public_host(self.apply_url) is None and public_host(self.source_url) is not None:
            self.apply_url = self.source_url
        return self

    @model_validator(mode="after")
    def _text_can_be_stored(self) -> "NormalizedListing":
        self.title = self.title[:MAX_NAME_CHARS]
        self.company_name = self.company_name[:MAX_NAME_CHARS]
        self.description_raw = without_pictures(self.description_raw)[:MAX_DESCRIPTION_CHARS]
        self.meta = storable(self.meta)
        return self


class SourceAdapter(Protocol):
    """Every adapter implements this. requires_browser MUST be False unless a
    source genuinely needs JS rendering (Doc 04 sec 5) - check for an
    underlying JSON/XHR endpoint before ever setting it True."""

    source_slug: str
    requires_browser: bool

    def fetch(self) -> Iterable[RawListing]: ...

    def parse(self, raw: RawListing) -> NormalizedListing: ...

    def health(self) -> Literal["ok", "degraded", "broken"]: ...
