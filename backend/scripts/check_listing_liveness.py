"""Check destinations on source cadence and close confirmed removed listings.

Usage:
    uv run python -m scripts.check_listing_liveness
    uv run python -m scripts.check_listing_liveness --apply
"""

import argparse
from collections import Counter
from os import getenv
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.db import make_engine
from pipeline.liveness import (
    DEFAULT_LIMIT,
    DEFAULT_MAX_SECONDS,
    INCONCLUSIVE_REASONS,
    SKIP_REASONS,
    TIME_KINDS,
    LivenessResult,
    check_listing_liveness,
)
from pipeline.revalidate import notify_changed
from scripts.cli import positive_int

MAINTENANCE_STATEMENT_TIMEOUT = "120s"
WORKDAY_TENANT_REPORT_LIMIT = 40
WORKDAY_TENANT_OUTCOMES = (
    "requested",
    "verified",
    "absent",
    "not_attempted_circuit",
    "not_attempted_budget",
    "list_unmatched",
    "list_absent",
    "list_partial",
    *(f"inconclusive_{reason}" for reason in INCONCLUSIVE_REASONS),
)


def _time_line(label: str, timing: dict[str, float]) -> str:
    fields = " ".join(f"{key}_s={timing.get(key, 0):.2f}" for key in (*TIME_KINDS, "active"))
    return f"LIVENESS TIME {label}: {fields}"


def _summary_lines(result: LivenessResult) -> list[str]:
    lines = []
    for source, counts in sorted(result.by_source.items()):
        lines.append(
            f"LIVENESS SOURCE {source}: requested={counts.requested} scanned={counts.scanned} "
            f"verified={counts.alive} "
            f"closed={counts.closed} reopened={counts.reopened} inconclusive={counts.inconclusive} "
            f"absent={counts.closed + counts.not_applied} not_applied={counts.not_applied} "
            f"not_attempted_circuit={counts.not_attempted_circuit} "
            f"not_attempted_budget={counts.not_attempted_budget} "
            f"oldest_due_hours={counts.oldest_due_hours:.2f}"
        )
        lines.append(_time_line(source, result.source_time.get(source, {})))
    for cluster, timing in sorted(result.workday_cluster_time.items()):
        lines.append(_time_line(f"WORKDAY {cluster}", timing))
    other = max(0.0, result.elapsed_seconds - result.total_time.get("active", 0))
    lines.append(
        f"{_time_line('total', result.total_time)} "
        f"other_s={other:.2f} elapsed_s={result.elapsed_seconds:.2f}"
    )

    def tenant_line(name: str, counts: Counter[str]) -> str:
        fields = " ".join(f"{key}={counts[key]}" for key in WORKDAY_TENANT_OUTCOMES)
        return f"WORKDAY TENANT {name}: {fields}"

    tenants = sorted(
        result.workday_tenants.items(),
        key=lambda entry: (-sum(entry[1][key] for key in WORKDAY_TENANT_OUTCOMES[1:]), entry[0]),
    )
    lines.extend(
        tenant_line(name, counts) for name, counts in tenants[:WORKDAY_TENANT_REPORT_LIMIT]
    )
    if tenants:
        total = Counter[str]()
        for _, counts in tenants:
            total.update(counts)
        lines.append(tenant_line("total", total))
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Refresh listing verification on source cadence with conservative closure."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview only (default).")
    mode.add_argument(
        "--apply", action="store_true", help="Record checks and apply proven closure/reopen."
    )
    parser.add_argument(
        "--limit",
        type=positive_int,
        default=DEFAULT_LIMIT,
        help=f"Maximum listings to scan (default: {DEFAULT_LIMIT}).",
    )
    parser.add_argument(
        "--max-seconds",
        type=positive_int,
        default=DEFAULT_MAX_SECONDS,
        help=f"Wall-clock budget in seconds (default: {DEFAULT_MAX_SECONDS}).",
    )
    args = parser.parse_args()

    engine = make_engine()
    changed_slugs: set[str] = set()
    with Session(engine) as session:
        session.execute(text(f"SET statement_timeout = '{MAINTENANCE_STATEMENT_TIMEOUT}'"))
        result = check_listing_liveness(
            session,
            apply=args.apply,
            limit=args.limit,
            max_seconds=args.max_seconds,
            freshness_mode=True,
            changed_slugs=changed_slugs if args.apply else None,
        )

    if args.apply:
        notify_changed(changed_slugs)
    print(f"mode: {'apply' if args.apply else 'dry-run'}", flush=True)
    print(f"listings scanned: {result.scanned}", flush=True)
    print(f"listings closed: {result.closed}", flush=True)
    print(f"listings alive: {result.alive}", flush=True)
    print(f"listings reopened: {result.reopened}", flush=True)
    print(f"listings inconclusive: {result.inconclusive}", flush=True)
    print(f"closed verdicts not applied: {result.not_applied}", flush=True)
    print(f"time budget exhausted: {'yes' if result.timed_out else 'no'}", flush=True)
    print(f"not_attempted_circuit: {result.not_attempted_circuit}", flush=True)
    print(f"not_attempted_budget: {result.not_attempted_budget}", flush=True)
    if not args.apply:
        print("dry-run only; no rows updated", flush=True)
    summary = _summary_lines(result)
    for line in summary:
        print(line, flush=True)
    for source, counts in sorted(result.by_source.items()):
        reasons = " ".join(f"{reason}={counts.reasons[reason]}" for reason in INCONCLUSIVE_REASONS)
        print(f"LIVENESS INCONCLUSIVE {source}: {reasons}", flush=True)
        if counts.not_applied:
            rejections = " ".join(
                f"{reason}={count}" for reason, count in sorted(counts.not_applied_reasons.items())
            )
            print(f"LIVENESS CLOSED NOT APPLIED {source}: {rejections}", flush=True)
        if counts.skipped:
            skips = " ".join(f"{reason}={counts.reasons[reason]}" for reason in SKIP_REASONS)
            print(f"LIVENESS SKIPPED {source}: total={counts.skipped} {skips}", flush=True)
    if result.workday_list:
        counters = (
            "requests",
            "pages",
            "verified",
            *INCONCLUSIVE_REASONS,
            "404",
            "410",
            "exact_title_requests",
            "exact_title_verified",
            "list_absent",
        )
        details = " ".join(f"{key}={result.workday_list[key]}" for key in counters)
        line = f"LIVENESS WORKDAY LIST: {details}"
        print(line, flush=True)
        summary.append(line)
    if path := getenv("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as report:
            report.write(
                "\n## Listing liveness\n\n"
                f"Scanned **{result.scanned}**. Skipped by circuit "
                f"**{result.not_attempted_circuit}**. Skipped by budget "
                f"**{result.not_attempted_budget}**. Time budget exhausted "
                f"**{'yes' if result.timed_out else 'no'}**\n\n"
                "Timing categories can overlap. Active time counts each second once. "
                "Other time includes SQL, DNS, and scheduling. Oldest due age measures "
                "hours past queue eligibility at the start of the run.\n\n"
                "```text\n" + "\n".join(summary) + "\n```\n"
            )


if __name__ == "__main__":
    try:
        main()
    except SQLAlchemyError:
        print("LIVENESS: unavailable errors=1", flush=True)
        raise SystemExit(1) from None
