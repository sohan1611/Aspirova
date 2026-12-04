"""Repair text pay attached to unsupported currencies on active roles.

From backend/, run python -m scripts.backfill_foreign_currency_pay to preview.
Pass --apply to write the changes.
"""

import argparse

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from core.db import make_engine
from core.models import Opportunity
from pipeline.role_signals import has_foreign_currency_amount, role_signals

BATCH_SIZE = 500
SAMPLE_LIMIT = 10


def backfill_foreign_currency_pay(session: Session, *, apply: bool = False) -> dict[str, int]:
    counts = dict.fromkeys(("scanned", "matched", "changed" if apply else "would_change"), 0)
    samples: list[str] = []
    last_id = 0
    pay = Opportunity.meta["compensation"]
    while True:
        query = (
            select(
                Opportunity.id,
                Opportunity.slug,
                Opportunity.title,
                Opportunity.description_raw,
                Opportunity.category,
                Opportunity.country,
                Opportunity.meta,
            )
            .where(
                Opportunity.id > last_id,
                Opportunity.status == "active",
                Opportunity.category.in_(("job", "internship")),
                Opportunity.description_raw.is_not(None),
                pay["source"].astext == "text",
                pay["currency"].astext.in_(("USD", "CAD", "AUD", "SGD")),
            )
            .order_by(Opportunity.id)
            .limit(BATCH_SIZE)
        )
        if apply:
            # Keep the source and metadata stable until this batch is committed.
            query = query.with_for_update()
        rows = session.execute(query).all()
        if not rows:
            break
        for row in rows:
            counts["scanned"] += 1
            if not has_foreign_currency_amount(row.description_raw):
                continue
            counts["matched"] += 1
            replacement = role_signals(
                row.title, row.description_raw, row.category, row.country
            ).get("compensation")
            if replacement == row.meta["compensation"]:
                continue
            if apply:
                meta = dict(row.meta)
                if replacement is None:
                    del meta["compensation"]
                else:
                    meta["compensation"] = replacement
                session.execute(
                    update(Opportunity).where(Opportunity.id == row.id).values(meta=meta)
                )
            counts["changed" if apply else "would_change"] += 1
            if len(samples) < SAMPLE_LIMIT:
                samples.append(row.slug)
        last_id = rows[-1].id
        if apply:
            session.commit()
    session.rollback()
    for name, count in counts.items():
        print(f"{name}: {count}")
    for slug in samples:
        print(f"sample: {slug}")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write changes in batches.")
    args = parser.parse_args()
    print("mode: apply" if args.apply else "mode: dry-run")
    with Session(make_engine()) as session:
        backfill_foreign_currency_pay(session, apply=args.apply)


if __name__ == "__main__":
    main()
