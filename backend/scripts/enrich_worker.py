"""Bounded opportunity-enrichment worker for scheduled batch execution."""

import argparse

from sqlalchemy.orm import Session

from core.db import make_engine
from pipeline.enrich import enrich_pending
from pipeline.revalidate import notify_changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=100, help="Maximum opportunities to enrich")
    args = parser.parse_args()

    engine = make_engine()
    changed_slugs: set[str] = set()
    try:
        with Session(engine) as session:
            result = enrich_pending(session, limit=args.limit, changed_slugs=changed_slugs)
            print(f"opportunity enrichment: {result}", flush=True)
    finally:
        if changed_slugs:
            notify_changed(changed_slugs)


if __name__ == "__main__":
    main()
