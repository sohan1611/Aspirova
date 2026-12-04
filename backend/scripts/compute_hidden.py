"""Recompute deterministic hidden-opportunity flags."""

from sqlalchemy.orm import Session

from core.db import make_engine
from pipeline.hidden import recompute_hidden
from pipeline.revalidate import notify_changed


def main() -> None:
    engine = make_engine()
    with Session(engine) as session:
        changed_slugs: set[str] = set()
        hidden_count = recompute_hidden(session, changed_slugs=changed_slugs)
        session.commit()
        if changed_slugs:
            notify_changed(changed_slugs)
        print(f"hidden opportunities: {hidden_count}", flush=True)


if __name__ == "__main__":
    main()
