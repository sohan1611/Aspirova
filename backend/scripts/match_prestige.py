"""Match local companies to bundled prestige ranks.

The matching itself lives in pipeline/company_ranks.py; this is its command line.
"""

import argparse

from sqlalchemy.orm import Session

from core.db import make_engine
from pipeline.company_ranks import BATCH_SIZE, PRESTIGE_PATH, match_prestige
from scripts.cli import positive_int

__all__ = ["PRESTIGE_PATH", "match_prestige", "main"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Report matches without writing")
    parser.add_argument("--reset", action="store_true", help="Clear existing ranks before matching")
    parser.add_argument(
        "--batch-size",
        type=positive_int,
        default=BATCH_SIZE,
        help="Companies to scan between commits",
    )
    args = parser.parse_args()

    engine = make_engine()
    with Session(engine) as session:
        result = match_prestige(
            session,
            dry_run=args.dry_run,
            reset=args.reset,
            batch_size=args.batch_size,
        )

    action = "would rank" if args.dry_run else "ranked"
    print(
        "prestige match: "
        f"scanned {result['scanned']}, {action} {result['ranked']}, "
        f"unranked {result['unranked']}",
        flush=True,
    )
    if args.dry_run and result["examples"]:
        print("example matches:", flush=True)
        for example in result["examples"]:
            print(f"  {example}", flush=True)


if __name__ == "__main__":
    main()
