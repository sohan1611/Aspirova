"""Review listing quality findings. Reads by default; writes require --apply."""

import argparse
import os

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer

from core import models
from core.listing_quality import CODES, OVERRIDE_KEY, derive_listing_quality, findings

DEFAULT_LIMIT = 50


def set_decision(opportunity: models.Opportunity, code: str, reason: str, *, confirm: bool) -> bool:
    """Prepare one manual decision using the current canonical evidence."""
    meta = dict(opportunity.meta or {})
    overrides = dict(meta.get(OVERRIDE_KEY) or {})
    quality = opportunity.listing_quality or derive_listing_quality(opportunity)
    matching = next(
        (issue for issue in findings(quality, meta if confirm else None) if issue["code"] == code),
        None,
    )
    previous = overrides.get(code, {})
    if matching is None:
        matching = previous.get("finding")
    if matching is None:
        raise ValueError("This listing has no finding for the requested code")
    decision = {"state": "confirmed" if confirm else "clear", "reason": reason, "finding": matching}
    if previous == decision:
        return False
    overrides[code] = decision
    meta[OVERRIDE_KEY] = overrides
    opportunity.meta = meta
    return True


def list_findings(session: Session, code: str | None, limit: int) -> None:
    opportunity = models.Opportunity
    for key in (code,) if code else CODES:
        decision = opportunity.meta[OVERRIDE_KEY][key]["state"].as_string()
        rows = session.execute(
            select(opportunity.slug, opportunity.listing_quality, opportunity.meta)
            .where(
                (
                    opportunity.listing_quality.contains({"issues": [{"code": key}]})
                    | (decision == "confirmed")
                ),
                decision.is_distinct_from("clear"),
            )
            .order_by(opportunity.id)
            .limit(limit)
        )
        print(key)
        for slug, quality, meta in rows:
            for item in findings(quality, meta):
                if item["code"] == key:
                    print(f"  {slug} [{item['severity']}] {item['evidence']!r}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--clear", metavar="SLUG")
    actions.add_argument("--confirm", metavar="SLUG")
    parser.add_argument("--code", choices=CODES)
    parser.add_argument("--reason")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="maximum rows per code")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    slug = args.clear or args.confirm
    if slug and (not args.code or not (args.reason or "").strip()):
        parser.error("--clear and --confirm require --code and a non-blank --reason")
    if not slug and (args.apply or args.reason):
        parser.error("--apply and --reason require --clear or --confirm")
    if not 1 <= args.limit <= 500:
        parser.error("--limit must be between 1 and 500")
    if not os.environ.get("DATABASE_URL", "").strip():
        parser.error("Set DATABASE_URL explicitly to the database you choose")

    from core.db import make_engine

    engine = make_engine()
    try:
        with Session(engine) as session:
            if not args.apply:
                session.connection().exec_driver_sql("SET TRANSACTION READ ONLY")
            if not slug:
                list_findings(session, args.code, args.limit)
                return
            query = (
                select(models.Opportunity)
                .options(defer(models.Opportunity.embedding))
                .where(models.Opportunity.slug == slug)
            )
            if args.apply:
                session.connection().exec_driver_sql("SET LOCAL lock_timeout = '3s'")
                query = query.with_for_update()
            listing = session.scalar(query)
            if listing is None:
                parser.error("Listing not found")
            try:
                changed = set_decision(
                    listing, args.code, args.reason.strip(), confirm=bool(args.confirm)
                )
            except ValueError as exc:
                parser.error(str(exc))
            if not args.apply:
                session.rollback()
                print(f"Dry run for {slug}: {'would record decision' if changed else 'unchanged'}")
                return
            session.commit()
            print(f"{slug}: {'decision recorded' if changed else 'unchanged'}")
        if changed:
            from pipeline.revalidate import notify_changed, refresh_api_details

            print(f"API refresh: {refresh_api_details([slug])}")
            print(f"Frontend revalidation: {notify_changed([slug])}")
    except SQLAlchemyError:
        parser.exit(1, "Listing review query failed.\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
