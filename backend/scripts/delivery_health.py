"""Founder CLI: counts, retry due intents, and dry-run-first dead-letter recovery.

python -m scripts.delivery_health counts
python -m scripts.delivery_health classify           # dry run
python -m scripts.delivery_health expire --apply     # retire stale queued mail
python -m scripts.delivery_health requeue             # dry run
python -m scripts.delivery_health requeue --apply     # safe transient dead rows only
python -m scripts.delivery_health drain
"""

import argparse
import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import models
from core.config import get_settings
from core.db import make_engine
from core.email_health import provider_health
from core.email_outbox import (
    DeliveryMetrics,
    classify,
    drain,
    expire_queued,
    queue_health,
    requeue_dead,
    utcnow,
)


def print_run(metrics: DeliveryMetrics) -> None:
    print(
        "email delivery: " + " ".join(f"{k}={v}" for k, v in metrics.counts().items()),
        flush=True,
    )
    if metrics.cloudflare_configuration_errors:
        print(
            f"::error::Cloudflare email configuration errors={metrics.cloudflare_configuration_errors}",
            flush=True,
        )
    if metrics.cloudflare_auth_failures:
        print(
            f"::error::Cloudflare email authorization failures={metrics.cloudflare_auth_failures}",
            flush=True,
        )


def print_queue_health(session: Session) -> None:
    health, terminal = queue_health(session)
    print("email queue: " + json.dumps({"priority": health, "terminal": terminal}), flush=True)
    if terminal:
        print(f"::warning::Historical email failures terminal={terminal}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["counts", "requeue", "drain", "classify", "expire"])
    parser.add_argument("--apply", action="store_true", help="Apply expiry or dead-letter recovery")
    args = parser.parse_args()
    metrics = DeliveryMetrics()
    try:
        _run_command(args, metrics)
    except Exception as error:
        # Avoid tracebacks containing a connection URL or provider data.
        print(
            f"::error::Email delivery health uncaught_exceptions=1 type={type(error).__name__}",
            flush=True,
        )
        raise SystemExit(1) from None
    finally:
        if args.command == "drain":
            print_run(metrics)
    if metrics.systemic_failure():
        raise SystemExit(1)


def _run_command(args: argparse.Namespace, metrics: DeliveryMetrics) -> None:
    with Session(make_engine()) as session:
        if args.command == "counts":
            unknown_groups = get_settings().unknown_cloudflare_groups
            rows = session.execute(
                select(models.EmailOutbox.status, models.EmailOutbox.kind, func.count())
                .group_by(models.EmailOutbox.status, models.EmailOutbox.kind)
                .order_by(models.EmailOutbox.kind, models.EmailOutbox.status)
            )
            print(
                json.dumps(
                    {
                        "counts": [{"status": s, "kind": k, "count": n} for s, k, n in rows],
                        "providers": provider_health(session, utcnow()),
                        **({"unknown_cloudflare_groups": unknown_groups} if unknown_groups else {}),
                    }
                )
            )
        elif args.command == "requeue":
            counts = requeue_dead(session, apply=args.apply)
            session.commit() if args.apply else session.rollback()
            print(json.dumps({"applied": args.apply, **counts}))
        elif args.command == "expire" and args.apply:
            counts = expire_queued(session)
            session.commit()
            print(json.dumps(counts, sort_keys=True))
        elif args.command in {"classify", "expire"}:
            print(json.dumps(classify(session), sort_keys=True))
        else:
            drain(session, metrics=metrics)
            print_queue_health(session)


if __name__ == "__main__":
    main()
