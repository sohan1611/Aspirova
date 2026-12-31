"""Ingest pipeline: adapter output -> raw_listings -> dedup -> canonical
opportunities, with full provenance (Doc 03 sec 3.3-3.5, Doc 04 sec 7 & 9).
Idempotent at every stage - re-running the same raw listing makes zero new
rows (Doc 04 sec 9: "re-running a crawl must not create duplicate canonical
opps").

Set-based bulk refactor (Doc handoffs/PHASE-2-HANDOFF.md sec 2/5, "Lever
1"): the original per-listing implementation issued ~5 serial DB round
trips PER LISTING (existing raw_listing lookup, existing opportunity
lookup, dedup fuzzy-match query, slug-collision check, provenance lookup) -
at 12 companies/~2,300 listings this already cost 12m45s against the
high-latency GH-Actions-to-Supabase link, near the 25-minute timeout (Doc
handoffs/PHASE-1-REPORT.md sec 4a); 3-5x the source count would blow it.

`load_board_state()` now does ONE bulk read each of a source's existing
raw_listings, this company's opportunities (any status - the identity and
slug paths below both match regardless of status, same as the original
per-listing code), and their provenance links, up front. `ingest_one()`
resolves the identity fast-path and slug-collision fallback via in-memory
dict lookups against that state instead of per-listing queries.

The one deliberate exception: the fuzzy dedup match
(pipeline/dedup.py's find_matching_opportunity, backed by Postgres's
pg_trgm similarity()) still issues one query per genuinely-new listing
that reaches it. Reimplementing trigram similarity in Python risks
silently diverging from the exact, carefully-tuned-against-real-data
threshold behavior documented in dedup.py (an earlier 0.6 threshold looked
fine on synthetic data and produced real false merges there - see that
file's "THRESHOLD HISTORY"). This path is the minority case on any
steady-state re-crawl (it only fires for brand-new postings, not the
identity-matched majority a 2-hourly re-crawl mostly sees - SQLAlchemy's
default autoflush keeps it consistent with any not-yet-flushed new
opportunities from earlier in the same batch), so it does not reintroduce
the round-trip-per-listing problem this refactor exists to fix.
"""

# `content_hash` answers "did the upstream payload change at all?"; the
# comparison in `ingest_one` answers "would the rendered page look different?"
# Only the latter should trigger a regeneration.

import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import delete, func, inspect, or_, select, update
from sqlalchemy.orm import Session, defer
from sqlalchemy.orm.attributes import set_committed_value

from core import models
from core.adapters import NormalizedListing, RawListing
from core.destination import DIRECT_SOURCE_SLUGS, classify_destination
from core.listing_quality import OVERRIDE_KEY, QUALITY_VERSION, findings, title_mentions_cycle
from core.listing_safety import has_manual_closure, safety_flag
from core.posting_dates import sanitize_posting_date
from core.summarise import (
    meta_with_summary_source,
    meta_without_summary_source,
    summarise_description,
    summary_source,
)
from core.textclean import fix_multiline_text, fix_text, without_pictures
from pipeline.competition_signals import merge_competition_signals
from pipeline.dedup import find_matching_opportunity
from core.location_country import derive_country
from core.normalize import normalize_title, slugify
from pipeline.role_signals import merge_role_signals
from pipeline.skills import extract_opportunity_skills

RAW_LISTING_EXTERNAL_ID_CHUNK_SIZE = 500
# Keeps one read-ahead well inside the 20-second query limit: whole listings,
# with their descriptions, are read. A company with more is read on its own.
PRELOAD_MAX_LISTINGS = 500
# Its text is written by hand after checking the organiser's page, so it is never
# judged by length (see _fuller_description).
REVIEWED_SOURCE = "curated_events"
ROLE_DISPLAY_KEYS = ("compensation", "duration_months", "part_time", "job_offer", "timing")


def _listing_meta(
    normalized: NormalizedListing, country: str | None, existing: dict | None = None
) -> dict | None:
    protected = {
        OVERRIDE_KEY,
        "safety",
        "closed_reason",
        "duplicate_of",
        "corrections",
        "deadline_override",
        "company_override",
        "alert_reopened_after",
        "alert_reopened_at",
        "liveness_reopened_at",
        "raw_posted_at",
    }
    incoming = {k: v for k, v in _copy_meta(normalized.meta).items() if k not in protected}
    meta = {**_copy_meta(existing), **incoming}
    if normalized.category not in {"internship", "job"}:
        # Refresh source-owned competition signals as before; retain only the
        # founder-owned keys from prior metadata.
        meta = {**incoming, **{k: v for k, v in _copy_meta(existing).items() if k in protected}}
        return merge_competition_signals(meta, normalized.category) or None
    old_pay = (existing or {}).get("compensation")
    incoming_pay = meta.get("compensation")
    incoming_unstop = isinstance(incoming_pay, dict) and incoming_pay.get("source") == "unstop"
    if isinstance(old_pay, dict) and old_pay.get("source") == "unstop" and not incoming_unstop:
        meta["compensation"] = old_pay
    return (
        merge_role_signals(
            meta, normalized.title, normalized.description_raw, normalized.category, country
        )
        or None
    )


def _role_display_meta(meta: dict | None) -> dict:
    return {key: (meta or {}).get(key) for key in ROLE_DISPLAY_KEYS}


def _make_opportunity_slug(company_name: str, title: str, raw: RawListing) -> str:
    base = slugify(f"{company_name}-{title}")[:80] or "opportunity"
    # Disambiguator derived from the listing that CREATED this opportunity -
    # never recomputed on a later dedup merge, so existing slugs/links never
    # change once set (Doc 03 sec 3.4).
    disambiguator = hashlib.sha256(f"{raw.external_id}|{raw.source_url}".encode()).hexdigest()[:8]
    return f"{base}-{disambiguator}"


def _copy_meta(meta: dict | None) -> dict:
    return dict(meta) if isinstance(meta, dict) else {}


def _extracted_summary_and_meta(
    *,
    description: str | None,
    title: str | None,
    meta: dict | None,
) -> tuple[str | None, dict | None]:
    summary = summarise_description(description, title=title)
    if summary is None:
        return None, meta_without_summary_source(meta)
    return summary, meta_with_summary_source(meta, "extracted")


def _refresh_extracted_summary(
    opportunity: models.Opportunity,
    *,
    meta: dict | None,
) -> None:
    # Extracted summaries keep cards useful while all but 45 active rows already
    # have long descriptions. They are placeholders only; an AI summary must
    # never be replaced by this deterministic fallback.
    if summary_source(opportunity.meta) == "ai":
        opportunity.meta = meta_with_summary_source(meta, "ai")
        return

    opportunity.summary, opportunity.meta = _extracted_summary_and_meta(
        description=opportunity.description_raw,
        title=opportunity.title,
        meta=meta,
    )


@dataclass
class BoardState:
    """Everything ingest_one() needs, pre-fetched once per board instead
    of re-queried per listing."""

    locked_transaction: object | None = field(default=None, init=False, repr=False)
    locked_ids: set[int] = field(default_factory=set, init=False, repr=False)
    raw_by_external_id: dict[str, models.RawListing] = field(default_factory=dict)
    opportunities_by_id: dict[int, models.Opportunity] = field(default_factory=dict)
    opportunities_by_slug: dict[str, models.Opportunity] = field(default_factory=dict)
    provenance_by_key: dict[tuple[int, int, str], models.OpportunitySource] = field(
        default_factory=dict
    )


def load_source_raw_listings(
    session: Session,
    source_id: int,
    external_ids: Iterable[str] | None = None,
) -> dict[str, models.RawListing]:
    # Ingestion replaces raw_payload but never reads it. Loading it for a whole
    # source passed the 20-second query limit on Unstop, about 13 KB a row, and
    # skipped listings (12 on 2026-12-17, 3 on 2026-12-29). Reading it from one
    # of these rows would cost a query per listing.
    query = (
        select(models.RawListing)
        .where(models.RawListing.source_id == source_id)
        .options(defer(models.RawListing.raw_payload))
    )
    if external_ids is None:
        raw_rows = session.scalars(query).all()
        return {raw.external_id: raw for raw in raw_rows}

    raw_by_external_id: dict[str, models.RawListing] = {}
    unique_external_ids = list(dict.fromkeys(external_ids))
    for start in range(0, len(unique_external_ids), RAW_LISTING_EXTERNAL_ID_CHUNK_SIZE):
        chunk = unique_external_ids[start : start + RAW_LISTING_EXTERNAL_ID_CHUNK_SIZE]
        raw_rows = session.scalars(query.where(models.RawListing.external_id.in_(chunk))).all()
        raw_by_external_id.update({raw.external_id: raw for raw in raw_rows})
    return raw_by_external_id


def claim_legacy_raw_listings(
    session: Session,
    source_id: int,
    board_state: BoardState,
    legacy_by_new_id: dict[str, str],
) -> int:
    """Rename only legacy rows linked to this board's company, in listing order."""
    candidates = {
        new_id: legacy_id
        for new_id, legacy_id in legacy_by_new_id.items()
        if new_id not in board_state.raw_by_external_id and "|" not in legacy_id
    }
    legacy_rows = load_source_raw_listings(session, source_id, candidates.values())
    claimed = 0
    for new_id, legacy_id in candidates.items():
        row = legacy_rows.get(legacy_id)
        if (
            row is None
            or row.opportunity_id is None
            or row.opportunity_id not in board_state.opportunities_by_id
        ):
            continue
        row.external_id = new_id
        board_state.raw_by_external_id[new_id] = row
        # Two listings may report the same old identity. The first owns it.
        del legacy_rows[legacy_id]
        claimed += 1
    return claimed


def load_board_state(
    session: Session,
    source_id: int,
    company_id: int | None,
    raw_by_external_id: dict[str, models.RawListing] | None = None,
) -> BoardState:
    if raw_by_external_id is None:
        raw_by_external_id = load_source_raw_listings(session, source_id)

    if company_id is None:
        return BoardState(raw_by_external_id)
    return _load_company_states(session, [company_id], raw_by_external_id)[company_id]


def _load_company_states(
    session: Session,
    company_ids: list[int],
    raw_by_external_id: dict[str, models.RawListing],
) -> dict[int, BoardState]:
    """Read the listings and source links of all these companies in two queries."""
    states = {company_id: BoardState(raw_by_external_id) for company_id in company_ids}
    state_by_opportunity_id: dict[int, BoardState] = {}
    for opportunity in session.scalars(
        select(models.Opportunity).where(models.Opportunity.company_id.in_(company_ids))
    ).all():
        state = states[opportunity.company_id]
        state.opportunities_by_id[opportunity.id] = opportunity
        state.opportunities_by_slug[opportunity.slug] = opportunity
        state_by_opportunity_id[opportunity.id] = state

    if state_by_opportunity_id:
        for link in session.scalars(
            select(models.OpportunitySource).where(
                models.OpportunitySource.opportunity_id.in_(state_by_opportunity_id.keys())
            )
        ).all():
            key = (link.opportunity_id, link.source_id, link.source_url or "")
            state_by_opportunity_id[link.opportunity_id].provenance_by_key[key] = link
    return states


def preload_companies(
    session: Session,
    raw_listings: Iterable[RawListing],
    raw_by_external_id: dict[str, models.RawListing],
    known_companies: dict[str, models.Company],
    board_states: dict[int, BoardState],
) -> None:
    """Read ahead the companies that these listings were linked to last time.

    Only saves round trips. A listing whose company is not found here (new,
    renamed, sharing its name with another company, or with too many listings)
    is looked up on its own when its turn comes.
    """
    linked_ids = {
        row.opportunity_id
        for raw in raw_listings
        if (row := raw_by_external_id.get(raw.external_id)) is not None
        and row.opportunity_id is not None
    }
    if not linked_ids:
        return
    names = (
        select(models.Company.name_normalized)
        .join(models.Opportunity, models.Opportunity.company_id == models.Company.id)
        .where(models.Opportunity.id.in_(linked_ids))
    )
    companies = session.scalars(
        select(models.Company)
        .where(models.Company.name_normalized.in_(names))
        .order_by(models.Company.id)
        .execution_options(populate_existing=True)
    ).all()
    same_name = Counter(company.name_normalized for company in companies)
    not_loaded: list[int] = []
    for company in companies:
        if same_name[company.name_normalized] == 1:
            known_companies.setdefault(company.name_normalized, company)
            if company.id not in board_states:
                not_loaded.append(company.id)
    if not not_loaded:
        return

    # One grouped count: company_id has no full index, so counting company by
    # company would scan every listing each time.
    counts = session.execute(
        select(models.Opportunity.company_id, func.count())
        .where(models.Opportunity.company_id.in_(not_loaded))
        .group_by(models.Opportunity.company_id)
        .order_by(models.Opportunity.company_id)
    ).all()
    to_load: list[int] = []
    room = PRELOAD_MAX_LISTINGS
    for company_id, count in counts:
        if count <= room:
            room -= count
            to_load.append(company_id)
    if to_load:
        board_states.update(_load_company_states(session, to_load, raw_by_external_id))


def _lock_existing_opportunity(
    session: Session,
    board_state: BoardState,
    opportunity_id: int,
) -> models.Opportunity:
    """Lock and refresh ONE opportunity right before a canonical write.

    A founder may correct a row after the board was loaded or between batch
    commits (TRUST-05). Re-reading the row under FOR UPDATE in the writing
    transaction means stale ORM state can never erase that correction.

    Only the row about to be written is locked. Locking every board row once
    per transaction re-read the whole board after every 25-listing batch
    commit: O(N^2 / 25) full rows (description, embedding), about 36 x 900
    for databricks, which took 652 s in crawl 44703841666 (2026-11-20) and
    pushed the ATS step past its budget. Callers skip the lock entirely when
    an unchanged listing writes nothing canonical.
    """
    transaction = session.get_transaction()
    if board_state.locked_transaction is not transaction:
        board_state.locked_ids.clear()
    if opportunity_id not in board_state.locked_ids:
        row = session.scalar(
            select(models.Opportunity)
            .where(models.Opportunity.id == opportunity_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is not None:
            board_state.opportunities_by_id[row.id] = row
            board_state.opportunities_by_slug[row.slug] = row
            board_state.locked_ids.add(row.id)
        board_state.locked_transaction = session.get_transaction()
    opportunity = board_state.opportunities_by_id.get(opportunity_id)
    if opportunity is None:
        raise ValueError(f"Linked opportunity no longer exists: {opportunity_id}")
    return opportunity


def _ensure_provenance(
    session: Session,
    board_state: BoardState,
    opportunity: models.Opportunity,
    source_id: int,
    raw: RawListing,
    raw_row: models.RawListing,
    *,
    is_primary: bool,
) -> None:
    key = (opportunity.id, source_id, raw.source_url or "")
    existing_link = board_state.provenance_by_key.get(key)
    if existing_link is None:
        existing_link = session.scalar(
            select(models.OpportunitySource).where(
                models.OpportunitySource.opportunity_id == opportunity.id,
                models.OpportunitySource.source_id == source_id,
                func.coalesce(models.OpportunitySource.source_url, "") == key[2],
            )
        )
        if existing_link is None:
            link = models.OpportunitySource(
                opportunity_id=opportunity.id,
                source_id=source_id,
                source_url=raw.source_url,
                raw_listing_id=raw_row.id,
                is_primary=is_primary,
            )
            session.add(link)
            board_state.provenance_by_key[key] = link
            return
        board_state.provenance_by_key[key] = existing_link

    if existing_link.raw_listing_id != raw_row.id:
        # Keep provenance pointing at the current raw_listings row - it can
        # go stale if raw_listings was pruned and a fresh row created on a
        # later crawl (Doc 03 sec 8 retention).
        existing_link.raw_listing_id = raw_row.id


def _would_upgrade_direct_apply_url(opportunity: models.Opportunity, raw: RawListing) -> bool:
    if raw.source_slug not in DIRECT_SOURCE_SLUGS:
        return False
    if classify_destination(opportunity.apply_url, None).kind == "job_board":
        return True
    return _left_former_board(opportunity, raw)


def _left_former_board(opportunity: models.Opportunity, raw: RawListing) -> bool:
    """The company's current board wins over a board it moved away from.

    After an ATS move (Sophos: Lever -> Ashby) the new board's postings dedup
    onto the old rows, keep them fresh, and leave the old ATS's dead apply
    link in place: 41 live Sophos rows 404'd on 2026-12-10 (audit N-14).
    A company has one ats_type, so this cannot flip-flop between two boards.
    """
    company = opportunity.company
    return (
        opportunity.primary_source in DIRECT_SOURCE_SLUGS
        and opportunity.primary_source != raw.source_slug
        and company is not None
        and company.ats_type == raw.source_slug
    )


def _blocks_canonical_writes(opportunity: models.Opportunity) -> bool:
    return (
        safety_flag(opportunity) is not None
        or opportunity.status == "withdrawn"
        or has_manual_closure(opportunity)
    )


def _fuller_description(
    opportunity: models.Opportunity, normalized: NormalizedListing, source: str
) -> str | None:
    """The longer of the stored and the new description. Pictures pasted into a
    stored one don't count, and go.

    A reviewed event is the exception: only its own source may change the text,
    and then the new text is taken even when it is shorter. On 2026-12-29 Unstop's
    longer copy of Speed Demon II replaced ours and told readers to register there.
    """
    stored = without_pictures(opportunity.description_raw)
    new = normalized.description_raw or ""
    if opportunity.primary_source == REVIEWED_SOURCE:
        return new if new and source == REVIEWED_SOURCE else stored
    return new if len(new) > len(stored or "") else stored


def _content_change_diff(
    opportunity: models.Opportunity,
    normalized: NormalizedListing,
    country: str | None,
    raw: RawListing,
) -> set[str]:
    """Canonical fields a changed raw payload would actually change, without writing.

    MUST mirror the `if content_changed:` block in ingest_one's identity branch.
    test_content_change_diff_mirrors_the_write_path pins the two together.

    A raw payload can change while nothing a student sees does. On 2026-11-19
    Greenhouse re-stamped `updated_at` on whole boards (databricks 862 jobs in
    one hour), every listing's hash changed, and each one paid the full write:
    lock, tag delete, re-extraction, embedding reset. That pushed the ATS step
    past its budget (crawl 44703841666).
    """
    description = _fuller_description(opportunity, normalized, raw.source_slug)
    values: dict[str, object] = {}
    if opportunity.primary_source is None or opportunity.primary_source == raw.source_slug:
        title = normalized.title
        values.update(
            title=title,
            title_normalized=normalize_title(title),
            location=normalized.location,
            country=country,
            is_remote=normalized.is_remote,
            apply_url=normalized.apply_url,
            category=normalized.category,
            description_raw=description,
            skills=extract_opportunity_skills(
                title, description or "", company_name=normalized.company_name
            ),
        )
        values["posted_at"], values["posted_at_kind"] = _posting_date_values(
            opportunity, raw.source_slug, normalized, refresh=True
        )
        if "deadline_override" not in (opportunity.meta or {}):
            values.update(
                deadline=normalized.deadline,
                deadline_confidence=normalized.deadline_confidence,
            )
        meta = _listing_meta(normalized, country, opportunity.meta)
    elif description != opportunity.description_raw:
        title = opportunity.title
        values.update(
            description_raw=description,
            skills=extract_opportunity_skills(
                title, description or "", company_name=normalized.company_name
            ),
        )
        meta = opportunity.meta
    else:
        return set()
    # Exactly what _refresh_extracted_summary would store.
    if summary_source(opportunity.meta) == "ai":
        values["meta"] = meta_with_summary_source(meta, "ai")
    else:
        values["summary"], values["meta"] = _extracted_summary_and_meta(
            description=description, title=title, meta=meta
        )

    def differs(field: str, current: object, value: object) -> bool:
        if field == "skills":  # extraction order is not a change (changed_slugs agrees)
            return sorted(current or []) != sorted(value or [])
        return current != value

    return {
        field
        for field, value in values.items()
        if differs(field, getattr(opportunity, field), value)
    }


def _posting_date_values(
    opportunity: models.Opportunity,
    source: str,
    normalized: NormalizedListing,
    *,
    refresh: bool,
) -> tuple[datetime | None, str | None]:
    current = (opportunity.posted_at, opportunity.posted_at_kind)
    incoming = (
        normalized.posted_at,
        normalized.posted_at_kind if normalized.posted_at is not None else None,
    )
    if opportunity.primary_source not in (None, source):
        return current
    # Some Greenhouse payloads omit first_published. Keep publication evidence
    # once obtained, and promote legacy rows even on a byte-identical payload.
    if source == "greenhouse":
        if opportunity.posted_at_kind == "published" and normalized.posted_at_kind != "published":
            return current
        if incoming[1] == "published" and opportunity.posted_at_kind != "published":
            return incoming
    if (
        refresh
        or opportunity.posted_at is None
        or (opportunity.posted_at_kind is None and opportunity.posted_at == normalized.posted_at)
    ):
        return incoming
    return current


def _stamp_posting_date(
    opportunity: models.Opportunity,
    source: str,
    normalized: NormalizedListing,
    rejected_date_meta: dict | None,
    *,
    refresh: bool,
    unlocked_session: Session | None = None,
) -> None:
    if opportunity.primary_source not in (None, source):
        return
    date, kind = _posting_date_values(
        opportunity, source, normalized, refresh=refresh or rejected_date_meta is not None
    )
    if (date, kind) != (opportunity.posted_at, opportunity.posted_at_kind):
        if (
            unlocked_session is not None
            and source == "greenhouse"
            and normalized.posted_at_kind != "published"
        ):
            # The cheap re-stamp path works from a board cache. Guard the SQL write
            # in case a concurrent ingest obtained first_published after it loaded.
            table = models.Opportunity.__table__
            stored = (
                unlocked_session.connection()
                .execute(
                    update(table)
                    .where(
                        table.c.id == opportunity.id,
                        or_(table.c.primary_source.is_(None), table.c.primary_source == source),
                        table.c.posted_at_kind.is_distinct_from("published"),
                    )
                    .values(posted_at=date, posted_at_kind=kind)
                    .returning(table.c.posted_at, table.c.posted_at_kind)
                )
                .one_or_none()
            )
            if stored is None:
                unlocked_session.expire(opportunity, ["posted_at", "posted_at_kind"])
            else:
                set_committed_value(opportunity, "posted_at", stored.posted_at)
                set_committed_value(opportunity, "posted_at_kind", stored.posted_at_kind)
        else:
            opportunity.posted_at, opportunity.posted_at_kind = date, kind
    if (
        rejected_date_meta
        and (opportunity.meta or {}).get("raw_posted_at") != rejected_date_meta["raw_posted_at"]
    ):
        opportunity.meta = {**(opportunity.meta or {}), **rejected_date_meta}


def _upgrade_direct_apply_url(
    opportunity: models.Opportunity,
    raw: RawListing,
    normalized: NormalizedListing,
    changed_slugs: set[str] | None,
) -> bool:
    if _would_upgrade_direct_apply_url(opportunity, raw):
        opportunity.apply_url = normalized.apply_url
        opportunity.primary_source = raw.source_slug
        if changed_slugs is not None:
            changed_slugs.add(opportunity.slug)
        return True
    return False


def _mark_seen(
    session: Session,
    opportunity: models.Opportunity,
    seen_opportunity_ids: set[int] | None,
    changed_slugs: set[str] | None,
) -> None:
    """Record that this crawl saw the listing. With a seen-ids set the caller
    stamps last_seen_at in one bulk UPDATE; without one it is stamped here."""
    models.refresh_destination_for_opportunity(session.connection(), opportunity)
    _refresh_quality(opportunity, changed_slugs)
    if seen_opportunity_ids is not None and opportunity.id is not None:
        seen_opportunity_ids.add(opportunity.id)
    else:
        opportunity.last_seen_at = func.now()


def _refresh_quality(opportunity: models.Opportunity, changed_slugs: set[str] | None) -> None:
    previous = opportunity.listing_quality
    state = inspect(opportunity)
    if (previous or {}).get("v") == QUALITY_VERSION and not any(
        state.attrs[name].history.has_changes()
        for name in (
            "title",
            "category",
            "description_raw",
            "meta",
            "posted_at",
            "posted_at_kind",
            "deadline",
            "apply_url",
            "destination_facts",
        )
    ):
        return
    if previous is None and models.refresh_campus_for_opportunity(opportunity):
        if changed_slugs is not None:
            changed_slugs.add(opportunity.slug)
    if models.refresh_listing_quality_for_opportunity(opportunity) and changed_slugs is not None:
        current = opportunity.listing_quality
        if (
            findings(previous, opportunity.meta, severity="conflict")
            != findings(current, opportunity.meta, severity="conflict")
            or (previous or {}).get("experienced_role") != current["experienced_role"]
        ):
            changed_slugs.add(opportunity.slug)


def _user_visible_fields(opportunity: models.Opportunity) -> dict:
    """The fields a reader sees; a change to any of them revalidates the page."""
    return {
        "title": opportunity.title,
        "location": opportunity.location,
        "country": opportunity.country,
        "is_remote": opportunity.is_remote,
        "apply_url": opportunity.apply_url,
        "category": opportunity.category,
        "deadline": opportunity.deadline,
        "deadline_confidence": opportunity.deadline_confidence,
        "description_raw": opportunity.description_raw,
        "summary": opportunity.summary,
        "display_meta": (
            _role_display_meta(opportunity.meta)
            if opportunity.category in {"internship", "job"}
            else opportunity.meta
        ),
        "skills": sorted(opportunity.skills or []),
    }


def _take_longer_description(
    opportunity: models.Opportunity, normalized: NormalizedListing, source: str
) -> bool:
    """Keep the description _fuller_description picks and re-derive what depends
    on it. Returns whether the description changed."""
    description = _fuller_description(opportunity, normalized, source)
    if description != opportunity.description_raw:
        opportunity.description_raw = description
        opportunity.skills = extract_opportunity_skills(
            opportunity.title,
            opportunity.description_raw or "",
            company_name=normalized.company_name,
        )
        _refresh_extracted_summary(opportunity, meta=opportunity.meta)
        return True
    return False


def _merge_into_existing(
    session: Session,
    board_state: BoardState,
    opportunity: models.Opportunity,
    source_id: int,
    raw: RawListing,
    raw_row: models.RawListing,
    normalized: NormalizedListing,
    seen_opportunity_ids: set[int] | None,
    changed_slugs: set[str] | None,
) -> bool | None:
    """Merge a new raw listing into an existing (already locked) opportunity:
    a better apply URL and a longer description are taken, nothing else.

    Returns None when the opportunity is blocked (safety flag, withdrawn or
    manually closed): the raw row is only linked to it. Otherwise returns
    whether the apply URL was upgraded.
    """
    if _blocks_canonical_writes(opportunity):
        raw_row.opportunity_id = opportunity.id
        raw_row.processed = True
        _ensure_provenance(
            session, board_state, opportunity, source_id, raw, raw_row, is_primary=False
        )
        return None
    upgraded = _upgrade_direct_apply_url(opportunity, raw, normalized, changed_slugs)
    if (
        _take_longer_description(opportunity, normalized, raw.source_slug)
        and changed_slugs is not None
    ):
        changed_slugs.add(opportunity.slug)
    _mark_seen(session, opportunity, seen_opportunity_ids, changed_slugs)
    return upgraded


def _refresh_linked_opportunity(
    session: Session,
    board_state: BoardState,
    source_id: int,
    raw: RawListing,
    raw_row: models.RawListing,
    normalized: NormalizedListing,
    country: str | None,
    rejected_date_meta: dict | None,
    seen_opportunity_ids: set[int] | None,
    changed_slugs: set[str] | None,
) -> tuple[models.Opportunity, bool]:
    """Refresh the opportunity this raw listing is already linked to.

    Ordinary re-stamps keep the unlocked fast path. Validation inputs, legacy
    rows and canonical changes re-read the row under lock; only the primary source may overwrite
    canonical fields, and another source may only lengthen the description.
    """
    cached = board_state.opportunities_by_id.get(raw_row.opportunity_id)
    if cached is None:
        # Rare: the linked row is outside this board's company cache.
        cached = _lock_existing_opportunity(session, board_state, raw_row.opportunity_id)
    if _blocks_canonical_writes(cached):
        # Blocked rows (safety, withdrawn, manual closure) are left alone
        # and not marked seen, exactly as in the locked re-check below.
        if not raw_row.processed:
            raw_row.processed = True
        _ensure_provenance(session, board_state, cached, source_id, raw, raw_row, is_primary=False)
        return cached, False
    payload_changed = raw_row.content_hash != raw.content_hash
    diff = _content_change_diff(cached, normalized, country, raw) if payload_changed else set()
    date_fields = {"posted_at", "posted_at_kind"}
    incoming_date = _posting_date_values(
        cached, raw.source_slug, normalized, refresh=payload_changed or bool(rejected_date_meta)
    )
    date_affects_quality = incoming_date != (cached.posted_at, cached.posted_at_kind) and (
        cached.deadline is not None or title_mentions_cycle(cached.title)
    )
    refresh_rejected_date = rejected_date_meta and (
        (cached.meta or {}).get("raw_posted_at") != rejected_date_meta["raw_posted_at"]
    )
    if (
        diff <= date_fields
        and (cached.listing_quality or {}).get("v") == QUALITY_VERSION
        and not date_affects_quality
        and not refresh_rejected_date
        and not _would_upgrade_direct_apply_url(cached, raw)
    ):
        # Date-only changes skip the per-listing locking SELECT.
        # last_seen_at is stamped in bulk through seen ids, and the
        # raw row plus posting-date changes flush as narrow UPDATEs
        # of only those columns (batched at the next commit), which cannot
        # overwrite a founder correction to any other field.
        if payload_changed:
            raw_row.content_hash = raw.content_hash
            raw_row.raw_payload = raw.raw_payload
        filled_from = cached.posted_at
        _stamp_posting_date(
            cached,
            raw.source_slug,
            normalized,
            rejected_date_meta,
            refresh=payload_changed,
            unlocked_session=session,
        )
        # A newly filled date is user-visible. __dict__ avoids reloading an
        # attribute the guarded UPDATE expired.
        if (
            changed_slugs is not None
            and filled_from is None
            and cached.__dict__.get("posted_at") is not None
        ):
            changed_slugs.add(cached.slug)
        _mark_seen(session, cached, seen_opportunity_ids, changed_slugs)
        if not raw_row.processed:
            raw_row.processed = True
        _ensure_provenance(session, board_state, cached, source_id, raw, raw_row, is_primary=False)
        return cached, False
    # A canonical write follows: re-read this one row under lock and
    # re-check, so a correction made since the board loaded is kept.
    opportunity = _lock_existing_opportunity(session, board_state, raw_row.opportunity_id)
    if _blocks_canonical_writes(opportunity):
        raw_row.processed = True
        _ensure_provenance(
            session, board_state, opportunity, source_id, raw, raw_row, is_primary=False
        )
        return opportunity, False
    upgraded = _upgrade_direct_apply_url(opportunity, raw, normalized, changed_slugs)
    content_changed = raw_row.content_hash != raw.content_hash

    if content_changed:
        raw_row.content_hash = raw.content_hash
        raw_row.raw_payload = raw.raw_payload
    if content_changed and (
        diff - date_fields
        or _content_change_diff(opportunity, normalized, country, raw) - date_fields
    ):
        previous_user_visible_fields = _user_visible_fields(opportunity)
        if opportunity.primary_source is None or opportunity.primary_source == raw.source_slug:
            opportunity.description_raw = _fuller_description(
                opportunity, normalized, raw.source_slug
            )
            opportunity.title = normalized.title
            opportunity.title_normalized = normalize_title(normalized.title)
            opportunity.location = normalized.location
            opportunity.country = country
            opportunity.is_remote = normalized.is_remote
            opportunity.apply_url = normalized.apply_url
            opportunity.category = normalized.category
            if "deadline_override" not in (opportunity.meta or {}):
                opportunity.deadline = normalized.deadline
                opportunity.deadline_confidence = normalized.deadline_confidence
            opportunity.skills = extract_opportunity_skills(
                normalized.title,
                opportunity.description_raw or "",
                company_name=normalized.company_name,
            )
            opportunity.embedding = None
            opportunity.embedding_model = None
            _refresh_extracted_summary(
                opportunity, meta=_listing_meta(normalized, country, opportunity.meta)
            )
            session.execute(
                delete(models.OpportunityTag).where(
                    models.OpportunityTag.opportunity_id == opportunity.id
                )
            )
        else:
            _take_longer_description(opportunity, normalized, raw.source_slug)
        current_user_visible_fields = _user_visible_fields(opportunity)
        if (
            changed_slugs is not None
            and previous_user_visible_fields != current_user_visible_fields
        ):
            changed_slugs.add(opportunity.slug)

    filled_from = opportunity.posted_at
    _stamp_posting_date(
        opportunity,
        raw.source_slug,
        normalized,
        rejected_date_meta,
        refresh=content_changed or upgraded,
    )
    if changed_slugs is not None and filled_from is None and opportunity.posted_at is not None:
        changed_slugs.add(opportunity.slug)

    _mark_seen(session, opportunity, seen_opportunity_ids, changed_slugs)
    raw_row.processed = True

    _ensure_provenance(session, board_state, opportunity, source_id, raw, raw_row, is_primary=False)

    return opportunity, False


def ingest_one(
    session: Session,
    board_state: BoardState,
    source_id: int,
    company_id: int | None,
    raw: RawListing,
    normalized: NormalizedListing,
    seen_opportunity_ids: set[int] | None = None,
    changed_slugs: set[str] | None = None,
) -> tuple[models.Opportunity, bool]:
    """Returns (opportunity, is_new_canonical_opportunity).

    Idempotent: a repeat call with byte-identical raw content (same
    content_hash) is a near-no-op unless posting evidence needs a refresh.

    Three paths, in order:
    1. The raw listing is already linked to an opportunity: refresh it
       (_refresh_linked_opportunity).
    2. Dedup finds the same role at the company, or the deterministic slug
       already exists: merge into it (_merge_into_existing).
    3. Otherwise insert a new opportunity.
    """
    posted_at, rejected_date_meta = sanitize_posting_date(
        normalized.posted_at, normalized.source_posted_at, None, now=datetime.now(UTC)
    )
    normalized = normalized.model_copy(
        update={
            "title": fix_text(normalized.title),
            "company_name": fix_text(normalized.company_name),
            "location": fix_text(normalized.location),
            "description_raw": fix_multiline_text(normalized.description_raw),
            "posted_at": posted_at,
        }
    )
    country = normalized.country or derive_country(normalized.location)
    raw_row = board_state.raw_by_external_id.get(raw.external_id)

    if raw_row is not None and raw_row.opportunity_id is not None:
        # Identity fast-path: this raw listing is already linked to a
        # canonical opportunity by (source_id, external_id) identity - the
        # strongest possible match, stronger than fuzzy dedup. Re-link and
        # refresh directly; never re-run dedup or risk creating a new
        # opportunity here.
        #
        # This is the fix for a real production bug (confirmed live: 2 of
        # ~2,321 listings in GH Actions run 28420810872): when a listing's
        # CONTENT changes (e.g. its location is edited) but raw_row already
        # points at an opportunity, the old code fell through to
        # find_matching_opportunity() - whose exact-location filter
        # correctly refuses to self-match a listing whose location just
        # changed, returning None - which then tried to INSERT a new
        # opportunity at the SAME deterministic slug (the hash suffix is
        # derived from external_id|source_url, neither of which changed),
        # raising opportunities_slug_key.
        return _refresh_linked_opportunity(
            session,
            board_state,
            source_id,
            raw,
            raw_row,
            normalized,
            country,
            rejected_date_meta,
            seen_opportunity_ids,
            changed_slugs,
        )

    if raw_row is None:
        raw_row = models.RawListing(
            source_id=source_id,
            source_url=raw.source_url,
            external_id=raw.external_id,
            content_hash=raw.content_hash,
            raw_payload=raw.raw_payload,
        )
        session.add(raw_row)
        board_state.raw_by_external_id[raw.external_id] = raw_row
    else:
        raw_row.content_hash = raw.content_hash
        raw_row.raw_payload = raw.raw_payload

    upgraded = False
    title_normalized = normalize_title(normalized.title)
    # Real DB query, deliberately not batched away - see module docstring.
    # Autoflush keeps this consistent with any new opportunity created
    # earlier in the same board's batch, even though it isn't committed yet.
    match = find_matching_opportunity(
        session, company_id, title_normalized, location=normalized.location
    )

    if match is not None:
        match = _lock_existing_opportunity(session, board_state, match.id)
        merged = _merge_into_existing(
            session,
            board_state,
            match,
            source_id,
            raw,
            raw_row,
            normalized,
            seen_opportunity_ids,
            changed_slugs,
        )
        if merged is None:
            return match, False
        upgraded = merged
        opportunity, is_new = match, False
    else:
        slug = _make_opportunity_slug(normalized.company_name, normalized.title, raw)
        existing_by_slug = board_state.opportunities_by_slug.get(slug)
        if existing_by_slug is not None:
            existing_by_slug = _lock_existing_opportunity(session, board_state, existing_by_slug.id)
        else:
            # Company corrections can move a row out of this board's company cache.
            existing_by_slug = session.scalar(
                select(models.Opportunity)
                .where(models.Opportunity.slug == slug)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        if existing_by_slug is not None:
            # Safety net for the variant where raw_listings was pruned
            # (Doc 03 sec 8 retention policy) but the opportunity it
            # originally created still exists: there's no raw_row to
            # identity-match through above, but the deterministic slug is
            # still a reliable merge key. Soft-merge instead of a hard
            # INSERT failure.
            opportunity = existing_by_slug
            merged = _merge_into_existing(
                session,
                board_state,
                opportunity,
                source_id,
                raw,
                raw_row,
                normalized,
                seen_opportunity_ids,
                changed_slugs,
            )
            if merged is None:
                return opportunity, False
            upgraded = merged
            is_new = False
        else:
            summary, meta = _extracted_summary_and_meta(
                description=normalized.description_raw,
                title=normalized.title,
                meta=_listing_meta(normalized, country),
            )
            opportunity = models.Opportunity(
                slug=slug,
                company_id=company_id,
                title=normalized.title,
                title_normalized=title_normalized,
                category=normalized.category,
                skills=extract_opportunity_skills(
                    normalized.title,
                    normalized.description_raw or "",
                    company_name=normalized.company_name,
                ),
                primary_source=raw.source_slug,
                location=normalized.location,
                country=country,
                is_remote=normalized.is_remote,
                description_raw=normalized.description_raw,
                summary=summary,
                apply_url=normalized.apply_url,
                posted_at=normalized.posted_at,
                first_seen_at=datetime.now(UTC),
                posted_at_kind=normalized.posted_at_kind if normalized.posted_at else None,
                deadline=normalized.deadline,
                meta=meta,
                deadline_confidence=normalized.deadline_confidence,
            )
            session.add(opportunity)
            is_new = True

    if not is_new and normalized.category in {"internship", "job"}:
        previous_role_meta = _role_display_meta(opportunity.meta)
        opportunity.meta = _listing_meta(normalized, country, opportunity.meta)
        if changed_slugs is not None and previous_role_meta != _role_display_meta(opportunity.meta):
            changed_slugs.add(opportunity.slug)

    _stamp_posting_date(
        opportunity, raw.source_slug, normalized, rejected_date_meta, refresh=upgraded
    )
    if not is_new:
        _refresh_quality(opportunity, changed_slugs)

    if is_new and changed_slugs is not None:
        changed_slugs.add(opportunity.slug)

    session.flush()  # need opportunity.id for the FKs below
    board_state.opportunities_by_id[opportunity.id] = opportunity
    board_state.opportunities_by_slug[opportunity.slug] = opportunity

    raw_row.opportunity_id = opportunity.id
    raw_row.processed = True

    _ensure_provenance(
        session, board_state, opportunity, source_id, raw, raw_row, is_primary=is_new
    )

    return opportunity, is_new
