"""Daily conservative calendar refresh. Usage: uv run python -m scripts.refresh_calendar."""

from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import logging
import os
from pathlib import Path
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from core.db import make_engine
from core.calendar_public import build_calendar
from core.calendar_reviews import (
    CalendarReview,
    load_calendar_reviews,
    record_source_observation,
    set_confirmation,
)
from core.calendar_reconciliation import CalendarReconciliation, reconcile_calendar
from core.hiring_calendar import (
    DEADLINE_FIELDS,
    IST,
    SLUG_BY_ROW_ID,
    at_day,
    calendar_closing_boundary,
    calendar_metadata,
    hard_closing,
    has_rolling_deadline,
    month_date,
    official_status,
    parse_calendar_date,
    projected_boundaries,
    projection_needed,
)
from core.models import Programme, ProgrammeEdition
from core.public_http import public_client
from pipeline.programme_verification import (
    CalendarPageFetcher,
    CalendarPageResult,
    extract_official_calendar_boundaries,
)
from pipeline.revalidate import PROGRAMME_PATHS, notify_changed
from scripts.import_calendar import import_calendar

logger = logging.getLogger(__name__)


class CalendarRefreshSummary(TypedDict):
    imported: int
    skipped: int
    checked: int
    updated: int
    rolled: int
    errors: int
    verification: dict[tuple[str, str | None], list[str]]


def warn_upcoming_unconfirmed(programme: Programme, *, error_class: str, now: datetime) -> None:
    today = now.astimezone(IST).date()
    horizon = today + timedelta(days=14)
    calendar = build_calendar(
        [programme], today, horizon, categories=[], statuses=[], q="", now=now
    )
    boundaries: list[tuple[date, str]] = []
    for item in calendar.items:
        edition = item.edition
        if edition.status == "closed":
            continue
        closing = calendar_closing_boundary(edition.closes_at, edition.closes_timezone)
        for kind, value in (
            ("opens", edition.opens_at),
            ("closes", None if item.metadata.deadline_rolling else closing),
        ):
            if value is not None and today <= (day := value.astimezone(IST).date()) <= horizon:
                boundaries.append((day, kind))
    if boundaries:
        day, kind = min(boundaries, key=lambda boundary: boundary[0])
        print(f"::warning::Calendar {programme.slug} class={error_class} {kind}={day.isoformat()}")


def _count(value: object) -> int:
    return len(value) if isinstance(value, (list, tuple, set, dict)) else int(value or 0)


def write_summary(summary: CalendarRefreshSummary, reconciliation: CalendarReconciliation) -> None:
    # Tolerates partial summaries (older callers, test doubles): the report is
    # diagnostics only and must never turn a successful refresh into a crash.
    groups = summary.get("verification") or {}
    unconfirmed = sum(
        len(slugs)
        for (outcome, _), slugs in groups.items()
        if outcome in {"inconclusive", "robots_disallowed"}
    )
    closed = len(groups.get(("closed", "not_found"), []))
    lines = [
        "## import_coverage",
        "",
        f"- Imported {summary.get('imported', 0)} of "
        f"{getattr(reconciliation, 'source_rows', 0)} source rows",
        f"- Published {getattr(reconciliation, 'published_total', 0)} "
        f"({getattr(reconciliation, 'published_dated', 0)} dated, "
        f"{getattr(reconciliation, 'published_rolling', 0)} rolling)",
        f"- Skipped {summary.get('skipped', 0)}; "
        f"pending import {_count(getattr(reconciliation, 'pending_import', 0))}; "
        f"unexplained {_count(getattr(reconciliation, 'unexplained', 0))}",
        "",
        "## verification",
        "",
        f"- Checked {summary.get('checked', 0)} programme pages",
        f"- Alive {len(groups.get(('alive', None), []))}",
        f"- Unconfirmed {unconfirmed}",
        f"- Closed {closed} (HTTP 404/410)",
        f"- Refresh failures {summary.get('errors', 0) - unconfirmed - closed}",
        f"- Edition changes {summary.get('updated', 0)}; "
        f"projected editions {summary.get('rolled', 0)}",
        "",
        "| Liveness | Error class | Count | Programmes |",
        "| --- | --- | ---: | --- |",
    ]
    failures = [
        (outcome, error_class, slugs)
        for (outcome, error_class), slugs in groups.items()
        if error_class is not None
    ]
    for outcome, error_class, slugs in sorted(failures):
        lines.append(f"| {outcome} | {error_class} | {len(slugs)} | {', '.join(sorted(slugs))} |")
    report = "\n".join(lines) + "\n"
    print(report, end="")
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write(report + "\n")


def apply_page(
    edition: ProgrammeEdition,
    html: str | None,
    *,
    now: datetime,
    cycle_start: datetime,
    deadline_rolling: bool = False,
    source_url: str | None = None,
) -> bool:
    tracked = ("status", "opens_at", *DEADLINE_FIELDS)
    before = tuple(getattr(edition, field) for field in tracked)
    if html:
        found = extract_official_calendar_boundaries(
            html, cycle_year=edition.year, cycle_start=cycle_start
        )
        new_opening, new_closing = found.get("opens_at"), found.get("closes_at")
        expected = edition.status == "expected"
        opening = new_opening.start if new_opening else None if expected else edition.opens_at
        closing = (
            new_closing.end
            if new_closing
            else None if expected or deadline_rolling else edition.closes_at
        )
        if found and (opening is None or closing is None or opening <= closing):
            # An expected boundary remains tentative unless this page verifies
            # it too. Do not silently promote the other historical boundary.
            edition.opens_at, edition.closes_at = opening, closing
            if expected:
                edition.status = "announced"
            if new_closing or expected:
                edition.closes_precision = new_closing.precision if new_closing else None
                edition.closes_timezone = new_closing.timezone if new_closing else None
                edition.closes_source_text = new_closing.source_text if new_closing else None
            if source_url:
                evidence = set_confirmation(
                    edition.calendar_evidence or {},
                    method="page_check",
                    source_url=source_url,
                    day=now.astimezone(IST).date(),
                )
                if new_opening:
                    evidence.update(
                        opens_precision=new_opening.precision, opens_timezone=new_opening.timezone
                    )
                edition.calendar_evidence = evidence
                edition.verified_at = now
            notes = edition.notes or ""
            for field in found:
                marker = f"calendar_exact_{field}"
                if marker not in notes:
                    notes += f"\n{marker}"
            edition.notes = notes.strip()
            if deadline_rolling and not new_closing and edition.opens_at is not None:
                opening = edition.opens_at.astimezone(IST)
                edition.closes_at = month_date(opening.year, opening.month, end=True)
                edition.closes_precision = "month"
                edition.closes_timezone = None
    actual_closing = hard_closing(edition.closes_at, edition.closes_precision)
    if deadline_rolling and "calendar_exact_closes_at" not in (edition.notes or ""):
        actual_closing = None
    edition.status = official_status(edition.status, edition.opens_at, actual_closing, now)
    return before != tuple(getattr(edition, field) for field in tracked)


def apply_review(edition: ProgrammeEdition, review: CalendarReview, *, now: datetime) -> bool:
    """Apply a review once to its authored edition, preserving later observations."""
    evidence = edition.calendar_evidence or {}
    authored = review.model_dump(mode="json", exclude_unset=True)
    if evidence.get("manual_review") == authored:
        return False
    evidence = {**evidence, "manual_review": authored}
    if review.outcome == "confirmed_current":
        evidence = set_confirmation(
            evidence,
            method="manual_review",
            source_url=str(review.official_url),
            day=review.reviewed_on,
        )
        edition.source_url = str(review.official_url)
        edition.verified_at = max(
            edition.verified_at or at_day(review.reviewed_on), at_day(review.reviewed_on)
        )
        if edition.status == "expected" and review.corrected_dates is not None:
            edition.status = "announced"
            # A historical boundary does not become official with the other one.
            edition.opens_at = edition.closes_at = None
            edition.closes_precision = edition.closes_timezone = edition.closes_source_text = None
        dates = review.corrected_dates
        if dates is not None and "opens" in dates.model_fields_set:
            opening = parse_calendar_date(dates.opens or "")
            edition.opens_at = opening.start
            evidence.update(opens_precision=opening.precision, opens_timezone=opening.timezone)
        if dates is not None and "closes" in dates.model_fields_set:
            closing = parse_calendar_date(dates.closes or "")
            edition.closes_at = closing.end
            edition.closes_precision = closing.precision or "unknown"
            edition.closes_timezone = closing.timezone
            edition.closes_source_text = dates.closes
            if edition.status == "closed" and closing.end is not None and closing.end > now:
                edition.status = "announced"
            if closing.end and "calendar_exact_closes_at" not in (edition.notes or ""):
                edition.notes = f"{edition.notes or ''}\ncalendar_exact_closes_at".strip()
    elif review.outcome == "programme_discontinued":
        edition.status = "discontinued"
    elif review.outcome == "historical_trend" and not evidence.get("confirmation_method"):
        evidence["confirmation_status"] = "historical_trend"
    edition.calendar_evidence = evidence
    return True


def roll_forward(session: Session, edition: ProgrammeEdition, *, now: datetime) -> bool:
    if edition.year >= 9999 or not projection_needed(
        edition.year,
        edition.status,
        edition.opens_at,
        edition.closes_at,
        now,
        closes_timezone=edition.closes_timezone,
    ):
        return False
    opening, closing = projected_boundaries(
        edition.opens_at, edition.closes_at, edition.closes_timezone
    )
    notes = "Projected next cycle from historical months. Verify the new official call."
    if "calendar_deadline_rolling" in (edition.notes or "") and "calendar_exact_closes_at" not in (
        edition.notes or ""
    ):
        notes += "\ncalendar_deadline_rolling"
    result = session.execute(
        insert(ProgrammeEdition)
        .values(
            programme_id=edition.programme_id,
            year=edition.year + 1,
            status="expected",
            opens_at=opening,
            closes_at=closing,
            closes_precision="month" if closing else None,
            source_url=edition.source_url,
            notes=notes,
        )
        .on_conflict_do_nothing(index_elements=["programme_id", "year"])
        .returning(ProgrammeEdition.id)
    )
    return result.scalar_one_or_none() is not None


def refresh_calendar(
    session: Session,
    fetcher: CalendarPageFetcher,
    *,
    now: datetime | None = None,
    reviews: dict[str, CalendarReview] | None = None,
) -> CalendarRefreshSummary:
    now = now or datetime.now(IST)
    reviews = load_calendar_reviews() if reviews is None else reviews
    imported = import_calendar(session)
    summary: CalendarRefreshSummary = {
        "imported": imported["imported"],
        "skipped": imported["skipped"],
        "checked": 0,
        "updated": 0,
        "rolled": 0,
        "errors": 0,
        "verification": defaultdict(list),
    }
    programmes = list(
        session.scalars(
            select(Programme)
            .options(selectinload(Programme.editions))
            .where(Programme.is_active.is_(True))
        )
    )
    for programme in programmes:
        meta = calendar_metadata(programme.slug, programme.name, programme.organiser)
        if not meta:
            continue
        try:
            with session.begin_nested():
                # Liveness belongs to the programme, and a page check only
                # verifies the newest cycle. Older editions still transition.
                editions = [
                    edition for edition in programme.editions if edition.status != "discontinued"
                ]
                if not editions:
                    continue
                latest = max(editions, key=lambda edition: edition.year)
                authored = next((e for e in editions if e.year == meta["cycle_year"]), latest)
                review = reviews.get(SLUG_BY_ROW_ID[meta["row_id"]])
                if review and authored.year == meta["cycle_year"]:
                    summary["updated"] += int(apply_review(authored, review, now=now))
                    if review.outcome == "programme_discontinued":
                        programme.is_active = False
                        continue
                    if review.replacement_source_url:
                        programme.url = str(review.replacement_source_url)
                source_url = programme.url
                try:
                    page = fetcher.fetch(source_url)
                except Exception as exc:
                    logger.warning(
                        "Calendar %s fetch failed (%s)", programme.slug, type(exc).__name__
                    )
                    page = CalendarPageResult("inconclusive", error_class="fetch_error")
                summary["checked"] += 1
                summary["verification"][page.liveness, page.error_class].append(programme.slug)
                logger.info(
                    "Calendar %s liveness=%s class=%s",
                    programme.slug,
                    page.liveness,
                    page.error_class or "-",
                )
                if page.liveness != "alive":
                    summary["errors"] += 1
                authored.calendar_evidence = record_source_observation(
                    authored.calendar_evidence or {},
                    url=source_url,
                    checked_on=now.astimezone(IST).date(),
                    liveness=page.liveness,
                    error_class=page.error_class,
                )
                for edition in editions:
                    # Intake applications can fall in the preceding year.
                    # Extraction also requires this edition's year in the block.
                    cycle_start = month_date(max(1, edition.year - 1), 1)
                    changed = apply_page(
                        edition,
                        # A missing page never closes an edition. Date-driven
                        # transitions still apply independently of liveness.
                        (
                            page.html
                            if edition is latest
                            and page.liveness == "alive"
                            and not meta.get("recurrence")
                            and not (edition is authored and review and review.corrected_dates)
                            else None
                        ),
                        now=now,
                        cycle_start=cycle_start,
                        deadline_rolling=has_rolling_deadline(meta, edition.notes),
                        source_url=source_url,
                    )
                    summary["updated"] += int(changed)
                    summary["rolled"] += int(roll_forward(session, edition, now=now))
                session.flush()
                # A refresh after a long gap must catch up in one run. Include
                # the next registration window even when its intake is next year.
                latest = session.scalar(
                    select(ProgrammeEdition)
                    .where(
                        ProgrammeEdition.programme_id == programme.id,
                        ProgrammeEdition.status != "discontinued",
                    )
                    .order_by(ProgrammeEdition.year.desc())
                    .limit(1)
                )
                while roll_forward(session, latest, now=now):
                    summary["rolled"] += 1
                    latest = session.scalar(
                        select(ProgrammeEdition).where(
                            ProgrammeEdition.programme_id == programme.id,
                            ProgrammeEdition.year == latest.year + 1,
                        )
                    )
                if page.liveness != "alive":
                    session.expire(programme, ["editions"])
                    warn_upcoming_unconfirmed(
                        programme, error_class=page.error_class or "fetch_error", now=now
                    )
        except Exception as exc:
            summary["errors"] += 1
            # Exception text may contain DB parameters. Only log the type.
            logger.warning("Calendar %s refresh failed (%s)", programme.slug, type(exc).__name__)
    return summary


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with public_client() as client, Session(make_engine()) as session:
        summary = refresh_calendar(session, CalendarPageFetcher(client))
        session.commit()
        notify_changed((), landing=False, paths=PROGRAMME_PATHS)
        # Re-read after commit (including raw INSERT roll-forwards). A failed gate
        # must leave the completed import/liveness work committed for inspection.
        reconciliation = reconcile_calendar(session, today=datetime.now(IST).date())
        logger.info(
            "Calendar reconciliation %s", json.dumps(reconciliation.to_dict(), sort_keys=True)
        )
        source_failures = sum(
            len(slugs)
            for (outcome, _), slugs in summary["verification"].items()
            if outcome != "alive"
        )
        failed = bool(
            reconciliation.pending_import
            or reconciliation.unexplained
            or summary["errors"] > source_failures
        )
    write_summary(summary, reconciliation)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
