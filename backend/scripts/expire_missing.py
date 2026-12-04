"""Mark active opportunities closed when proven absent from freshly crawled boards."""

from sqlalchemy.orm import Session

from core.db import make_engine
from pipeline.expire import expire_missing_opportunities
from pipeline.retirement import retire_dead_board_listings, retire_rolling_window_listings
from pipeline.revalidate import notify_changed


def main() -> None:
    engine = make_engine()
    with Session(engine) as session:
        changed_slugs: set[str] = set()
        closed_count = expire_missing_opportunities(session, changed_slugs=changed_slugs)
        dead_counts = retire_dead_board_listings(session, changed_slugs=changed_slugs)
        rolling_counts = retire_rolling_window_listings(session)
        session.commit()
        if changed_slugs:
            notify_changed(changed_slugs)
        print(f"opportunities marked closed: {closed_count}", flush=True)
        print(
            f"dead boards checked={len(dead_counts)} closed={sum(dead_counts.values())}", flush=True
        )
        for source, count in rolling_counts.items():
            print(f"freshness {source}: soft_stale={count}", flush=True)


if __name__ == "__main__":
    main()
