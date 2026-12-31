"""Resolve a listing's free-text company name to a canonical Company row -
needed by aggregator sources (Doc handoffs/PHASE-2-HANDOFF.md sec 2/5),
since ATS adapters are always pre-associated with a company at seed time
(scripts/seed_companies.py) but one aggregator fetch spans many different
companies whose only identity signal is a text string.

Exact match on the already-existing name_normalized blocking key (Doc 03
sec 7, core/normalize.py) - not fuzzy - is the deliberate Phase-2 cut:
cross-source company-name fuzzy matching is exactly the kind of problem
pipeline/dedup.py's own docstring already flags as a Phase-3 (embeddings)
concern for opportunity titles; extending that same caution to company
names avoids a second, unvalidated fuzzy-matching surface. A false SPLIT
(two Company rows for spelling variants of the same real company) is the
safer failure mode here, consistent with Doc 01 R5's preference for false
splits over false merges.

Source logo hints and missing domains are saved for the logo worker; new
hints reset negative results, while saved logos and manual decisions are protected.
"""

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import models
from core.domains import clean_domain
from core.textclean import fix_text
from core.normalize import company_key, normalize_company_name, slugify


def _would_change(company: models.Company, domain: str | None, logo_hint_url: str | None) -> bool:
    return company.logo_url is None and (
        (company.domain is None and domain is not None)
        or (
            company.logo_status != "manual"
            and logo_hint_url is not None
            and company.logo_hint_url != logo_hint_url
        )
    )


def resolve_company(
    session: Session,
    company_name: str,
    domain: str | None = None,
    *,
    logo_hint_url: str | None = None,
    known: dict[str, models.Company] | None = None,
) -> models.Company:
    """known holds the companies this crawl has already read, by normalized
    name. It is used and extended here; the caller clears it after a commit or rollback."""
    company_name = fix_text(company_name) or ""
    domain = clean_domain(domain, owner_key=company_key(company_name))
    name_normalized = normalize_company_name(company_name)
    remembered = known.get(name_normalized) if known is not None else None
    if remembered is not None and not _would_change(remembered, domain, logo_hint_url):
        return remembered
    # A write must start from the current row: the logo worker may have saved a
    # logo since this company was first read.
    existing = session.scalar(
        select(models.Company)
        .where(models.Company.name_normalized == name_normalized)
        .execution_options(populate_existing=known is not None)
    )
    if existing is not None:
        if known is not None:
            known[name_normalized] = existing
        if existing.logo_url is not None:
            return existing
        changed = False
        if existing.domain is None and domain is not None:
            domain_owner = session.scalar(
                select(models.Company.id).where(models.Company.domain == domain)
            )
            if domain_owner is None:
                existing.domain = domain
                changed = True
        if (
            existing.logo_status != "manual"
            and logo_hint_url is not None
            and existing.logo_hint_url != logo_hint_url
        ):
            existing.logo_hint_url = logo_hint_url
            changed = True
        if changed and existing.logo_status != "manual":
            existing.logo_status = None
        return existing

    base_slug = slugify(company_name)[:80] or "company"
    # Disambiguator from the normalized name, not raw input - two spellings
    # that normalize identically (whitespace/case/legal-suffix variants)
    # must resolve to the SAME slug attempt, so a retry lands on the
    # existing-row branch above rather than colliding on insert.
    disambiguator = hashlib.sha256(name_normalized.encode()).hexdigest()[:8]
    slug = f"{base_slug}-{disambiguator}"

    if domain is not None:
        domain_owner = session.scalar(
            select(models.Company.id).where(models.Company.domain == domain)
        )
        if domain_owner is not None:
            domain = None

    company = models.Company(
        slug=slug,
        name=company_name,
        name_normalized=name_normalized,
        domain=domain,
        logo_hint_url=logo_hint_url,
    )
    session.add(company)
    session.flush()  # need company.id for the caller's board_state/ingest
    if known is not None:
        known[name_normalized] = company
    return company
