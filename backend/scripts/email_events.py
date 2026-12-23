"""Founder CLI for pulling Cloudflare email events on demand."""

import argparse
import json
from dataclasses import asdict

from sqlalchemy.orm import Session

from core.cloudflare_email_events import pull_events
from core.config import get_settings
from core.db import make_engine


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pull", action="store_true", required=True)
    parser.parse_args()
    if not get_settings().cloudflare_email_queue_id.strip():
        return
    try:
        with Session(make_engine()) as session:
            counts = pull_events(session)
    except Exception:
        raise SystemExit("Email event pull failed") from None
    print(json.dumps(asdict(counts), sort_keys=True))
    if counts.errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
