"""Notification worker entrypoint (Doc handoffs/PHASE-2-HANDOFF.md sec
5). Runs on GitHub Actions cron, never the Render web dyno (Doc 02 sec
3.3's "crawler never runs on the API process" principle, extended here).
The daily digest combines opportunities and hackathons in one email.

Usage:
  uv run python -m scripts.notification_worker --digest
  uv run python -m scripts.notification_worker --instant-alerts
  uv run python -m scripts.notification_worker --company-alerts
  uv run python -m scripts.notification_worker --closing-soon
  uv run python -m scripts.notification_worker --saved-search-alerts
  uv run python -m scripts.notification_worker --weekly
"""

import argparse
import logging
from dataclasses import asdict
from time import monotonic

from sqlalchemy.orm import Session

from core.cloudflare_email_events import pull_events
from core.config import get_settings
from core.db import make_engine
from core.email_outbox import DeliveryMetrics, drain
from pipeline.closing_soon_alerts import send_closing_soon_alerts
from pipeline.company_alerts import send_company_alerts, send_instant_alerts
from pipeline.notifications import send_daily_digests
from pipeline.saved_search_alerts import send_saved_search_alerts
from pipeline.weekly_report import send_weekly_reports
from scripts.delivery_health import print_queue_health, print_run


def collect_delivery_events(session: Session) -> None:
    """Apply waiting bounces and complaints first. A queue outage never stops sending."""
    if not get_settings().cloudflare_email_queue_id.strip():
        return
    try:
        counts = asdict(pull_events(session))
    except Exception as error:
        session.rollback()
        print(f"::warning::Email events not collected type={type(error).__name__}", flush=True)
        return
    print("email events: " + " ".join(f"{k}={v}" for k, v in counts.items()), flush=True)
    if counts["errors"] or counts["malformed"]:
        print(
            f"::warning::Email events errors={counts['errors']} malformed={counts['malformed']}",
            flush=True,
        )


def main() -> None:
    # Only the budget summary logger: counts are safe in public Actions logs.
    budget_logger = logging.getLogger("core.email_budget")
    budget_logger.setLevel(logging.INFO)
    budget_logger.addHandler(logging.StreamHandler())
    budget_logger.propagate = False
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--digest",
        action="store_true",
        help="Send the combined daily opportunity and hackathon digest",
    )
    group.add_argument("--company-alerts", action="store_true", help="Send grouped company alerts")
    group.add_argument(
        "--instant-alerts", action="store_true", help="Send instant dream-company alerts"
    )
    group.add_argument(
        "--closing-soon", action="store_true", help="Send bookmarked deadline alerts"
    )
    group.add_argument(
        "--saved-search-alerts",
        action="store_true",
        help="Send saved-search alert emails",
    )
    group.add_argument("--weekly", action="store_true", help="Send weekly career reports")
    parser.add_argument("--max-seconds", type=int, help="Digest runtime limit (default: 1200)")
    args = parser.parse_args()
    if args.max_seconds is not None and args.max_seconds < 0:
        parser.error("--max-seconds must be non-negative")

    metrics = DeliveryMetrics()
    seconds = args.max_seconds if args.max_seconds is not None else 1200
    deadline = monotonic() + seconds if args.digest else None
    try:
        with Session(make_engine()) as session:
            collect_delivery_events(session)
            # Every selector also drains due API/founder mail and expired leases.
            drain(session, metrics=metrics, deadline=deadline)
            if args.digest:
                label = "daily digests"
                result = send_daily_digests(session, metrics=metrics, deadline=deadline)
            elif args.company_alerts:
                label = "company alerts"
                result = send_company_alerts(session, metrics=metrics)
            elif args.saved_search_alerts:
                label = "saved-search alerts"
                result = send_saved_search_alerts(session, metrics=metrics)
            elif args.closing_soon:
                label = "closing-soon alerts"
                result = send_closing_soon_alerts(session, metrics=metrics)
            elif args.weekly:
                label = "weekly career reports"
                result = send_weekly_reports(session, metrics=metrics)
            else:
                label = "instant alerts"
                result = send_instant_alerts(session, metrics=metrics)
            print(f"{label}: {result}", flush=True)  # public logs: counts only
            print_queue_health(session)
    except Exception as error:
        # Only the type: exception text can carry SQL parameters or provider bodies.
        print(
            f"::error::Notification worker uncaught_exceptions=1 type={type(error).__name__}",
            flush=True,
        )
        raise SystemExit(1) from None
    finally:
        print_run(metrics)
    if metrics.systemic_failure():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
