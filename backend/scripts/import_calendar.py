"""Idempotently import the founder's calendar. Safe on the pre-category-migration DB."""

from datetime import datetime
import logging

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db import make_engine
from core.hiring_calendar import (
    CALENDAR_META,
    DEADLINE_FIELDS,
    IST,
    METADATA,
    ROWS,
    at_day,
    calendar_zone,
    category_for,
    month_date,
    source_window,
)
from core.models import Programme, ProgrammeEdition
from pipeline.revalidate import PROGRAMME_PATHS, notify_changed

logger = logging.getLogger(__name__)


def _restore_expected_windows(
    session: Session, programme_id: int, meta: dict, window: dict
) -> None:
    """Fill undated seeded or formerly rolling editions from authored boundaries."""
    if window["rolling"]:
        return
    editions = session.scalars(
        select(ProgrammeEdition).where(
            ProgrammeEdition.programme_id == programme_id,
            ProgrammeEdition.status == "expected",
            ProgrammeEdition.opens_at.is_(None),
            ProgrammeEdition.closes_at.is_(None),
        )
    )
    for edition in editions:
        if (edition.calendar_evidence or {}).get("manual_review", {}).get("corrected_dates"):
            continue
        for field in ("opens_at", "closes_at"):
            boundary = window[field]
            if boundary is None:
                continue
            year = boundary.year + edition.year - meta["cycle_year"]
            value = (
                boundary
                if edition.year == meta["cycle_year"]
                else month_date(year, boundary.month, end=field == "closes_at")
            )
            setattr(edition, field, value)
        if edition.year == meta["cycle_year"]:
            edition.status = window["status"]
            for field in DEADLINE_FIELDS[1:]:
                setattr(edition, field, window[field])
        elif edition.closes_at is not None:
            edition.closes_precision = "month"
            edition.closes_timezone = None
        edition.source_url = edition.source_url or meta["source_url"]
        edition.notes = f"{edition.notes or ''}\n{window['notes']}".strip()


def _restore_opening_windows(session: Session, programme_id: int, meta: dict, window: dict) -> None:
    if not window["deadline_rolling"]:
        return
    editions = session.scalars(
        select(ProgrammeEdition).where(
            ProgrammeEdition.programme_id == programme_id,
        )
    )
    for edition in editions:
        if (edition.calendar_evidence or {}).get("manual_review", {}).get("corrected_dates"):
            continue
        notes = edition.notes or ""
        if "calendar_exact_closes_at" in notes:
            continue
        if edition.closes_at is not None:
            # Previously verified cutoffs take precedence over the source's
            # unfixed deadline. Keep the date and record its provenance.
            if "calendar_deadline_rolling" not in notes:
                edition.notes = f"{notes}\ncalendar_exact_closes_at".strip()
                if (
                    edition.closes_precision == "month"
                    and edition.closes_source_text == window["closes_source_text"]
                ):
                    edition.closes_precision = None
                    edition.closes_timezone = None
                    edition.closes_source_text = None
            continue
        if edition.opens_at is None:
            if edition.status != "expected" and (
                window["status"] == "expected" or edition.year != meta["cycle_year"]
            ):
                continue
            source_opening = window["opens_at"]
            year = source_opening.year + edition.year - meta["cycle_year"]
            edition.opens_at = source_opening.replace(year=year)
            if edition.status == "expected":
                edition.opens_at = month_date(year, source_opening.month)
        source_closing = window["closes_at"]
        source_opening = window["opens_at"]
        opening = edition.opens_at.astimezone(IST)
        source_year = source_opening.year + edition.year - meta["cycle_year"]
        if (opening.year, opening.month) == (source_year, source_opening.month):
            year = source_closing.year + edition.year - meta["cycle_year"]
            edition.closes_at = month_date(year, source_closing.month, end=True)
        else:
            edition.closes_at = month_date(opening.year, opening.month, end=True)
        edition.closes_precision = "month"
        edition.closes_timezone = None
        edition.closes_source_text = window["closes_source_text"]
        if "calendar_deadline_rolling" not in notes:
            edition.notes = f"{notes}\ncalendar_deadline_rolling".strip()


def _import_row(session: Session, slug: str, meta: dict) -> None:
    row = ROWS[meta["row_id"]]
    programme = session.scalar(select(Programme).where(Programme.slug == slug).with_for_update())
    if programme is None:
        programme = session.scalar(
            select(Programme)
            .where(
                Programme.organiser.ilike(meta["organiser"]),
                or_(Programme.name.ilike(row["opportunity"]), Programme.name.ilike(meta["name"])),
            )
            .with_for_update()
        )
    values = {
        "name": meta["name"],
        "organiser": meta["organiser"],
        "category": category_for(row),
        "url": row["official_portal"],
        "eligibility": (row.get("target_batch_eligibility") or "").strip() or None,
        "typical_window": f'{row["application_open"]} · {row["registration_deadline"]}',
        "country": "IN" if row["geography"].startswith("India") else None,
    }
    if programme is None:
        session.execute(
            insert(Programme)
            .values(slug=slug, tags=[], **values)
            .on_conflict_do_nothing(index_elements=["slug"])
        )
        programme = session.scalar(
            select(Programme).where(Programme.slug == slug).with_for_update()
        )
    else:
        # Keep the canonical slug stable. Known registry aliases are in metadata.
        for key, value in values.items():
            setattr(programme, key, value)
    session.flush()
    window = source_window(slug)
    verified_at = datetime.fromisoformat(row["source_checked_on"]).replace(tzinfo=IST)
    edition = session.scalar(
        select(ProgrammeEdition).where(
            ProgrammeEdition.programme_id == programme.id,
            ProgrammeEdition.year == meta["cycle_year"],
        )
    )
    # Repair dates omitted by the old rolling classification, including
    # projected editions, while preserving verification timestamps and status.
    _restore_opening_windows(session, programme.id, meta, window)
    _restore_expected_windows(session, programme.id, meta, window)
    # A current reviewed window takes precedence over the original authored source.
    if edition is not None and (edition.calendar_evidence or {}).get("manual_review", {}).get(
        "corrected_dates"
    ):
        return
    # A daily import must preserve crawler discoveries and later human checks.
    if edition is not None and edition.status != "expected" and window["status"] == "expected":
        return
    # An explicit closure advances an announced/open edition even when its
    # verification timestamp is equal to or newer than the authored date.
    advances_closure = (
        edition is not None
        and edition.status in {"announced", "open"}
        and window["status"] == "closed"
    )
    if edition is not None and edition.verified_at is not None and not advances_closure:
        if edition.verified_at >= verified_at:
            has_live_cutoff = "calendar_exact_closes_at" in (edition.notes or "")
            authored_closing = window["closes_at"]
            old_date_placeholder = (
                edition.closes_precision is None
                and authored_closing is not None
                and window["closes_precision"] in {"minute", "day"}
                and edition.closes_at
                == at_day(
                    authored_closing.astimezone(calendar_zone(window["closes_timezone"])).date(),
                    end=True,
                )
            )
            old_rolling_placeholder = (
                edition.verified_at == verified_at
                and edition.closes_precision is None
                and window["closes_precision"] == "minute"
                and (
                    edition.closes_at is None
                    or "calendar_deadline_rolling" in (edition.notes or "")
                )
            )
            if not has_live_cutoff and (
                old_date_placeholder
                or old_rolling_placeholder
                or (edition.closes_precision is None and edition.closes_at == authored_closing)
            ):
                # The same curated revision may now include an exact cutoff.
                # For newer checks, attach metadata only to a matching instant.
                for field in DEADLINE_FIELDS:
                    setattr(edition, field, window[field])
                if "calendar_exact_closes_at" in window["notes"]:
                    edition.notes = f"{edition.notes or ''}\ncalendar_exact_closes_at".strip()
            return
    if advances_closure and edition.verified_at is not None:
        verified_at = max(verified_at, edition.verified_at)
    edition_values = {key: window[key] for key in ("status", "opens_at", "notes", *DEADLINE_FIELDS)}
    edition_values.update(
        source_url=row.get("source_url", row["official_portal"]), verified_at=verified_at
    )
    if edition is None:
        session.execute(
            insert(ProgrammeEdition)
            .values(programme_id=programme.id, year=meta["cycle_year"], **edition_values)
            .on_conflict_do_nothing(index_elements=["programme_id", "year"])
        )
    else:
        for key, value in edition_values.items():
            setattr(edition, key, value)
    session.flush()


def import_calendar(session: Session) -> dict[str, int]:
    # Authored retirements also apply on the normal daily refresh path.
    for item in METADATA.get("watchlist", []):
        if item.get("inactive_programme_slug"):
            session.execute(
                update(Programme)
                .where(Programme.slug == item["inactive_programme_slug"])
                .values(is_active=False)
            )
    imported, skipped = 0, 0
    for slug, meta in CALENDAR_META.items():
        try:
            with session.begin_nested():
                _import_row(session, slug, meta)
            imported += 1
        except IntegrityError as exc:
            diagnostic = getattr(exc.orig, "diag", None)
            if getattr(diagnostic, "constraint_name", None) != "ck_programmes_category":
                raise
            skipped += 1
            logger.warning(
                "Calendar row %s (%s) skipped by ck_programmes_category. Apply alembic upgrade head",
                meta["row_id"],
                slug,
            )
    return {"imported": imported, "skipped": skipped}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with Session(make_engine()) as session:
        summary = import_calendar(session)
        session.commit()
        notify_changed((), landing=False, paths=PROGRAMME_PATHS)
    logger.info("Calendar import %s", summary)


if __name__ == "__main__":
    main()
