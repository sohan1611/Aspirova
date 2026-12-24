"""Read-only freshness SLO report. Never fetches destinations or prints rows/URLs."""

import argparse
from datetime import timedelta

from sqlalchemy import DateTime, and_, case, cast, func, literal, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.opportunity_filters import open_opportunity_filters
from core import models
from core.db import make_engine
from core.freshness import (
    ROLLING_FEED_SOURCES,
    SOURCE_CADENCE,
    cadence_value,
    stale_expression,
    verified_expression,
)
from pipeline.retirement import ats_board_token

SLO_EXCLUSIONS = {
    **dict.fromkeys(ROLLING_FEED_SOURCES, "rolling_window"),
    "workday": "bounded_workday",
}
BOARD_SOURCES = ("ashby", "lever", "greenhouse", "workable")
BOARD_REPORT_LIMIT = 200
MAX_BOARD_REPORT_LIMIT = 5000

DESTINATION_STATUSES = ("unchecked", "alive", "gone", "unknown", "sign_in_required", "invalid")


def _source_label():
    return case(
        {key: key for key in SOURCE_CADENCE},
        value=models.Opportunity.primary_source,
        else_="other",
    ).label("source")


def measure(connection: Connection | Session) -> list[dict]:
    verified_at = verified_expression()
    never_verified = verified_at.is_(None)
    hours = case(
        (never_verified, None),
        else_=func.greatest(0, func.extract("epoch", func.now() - verified_at) / 3600.0),
    )
    visible = (
        select(
            _source_label(),
            cadence_value("tier").label("tier"),
            cadence_value("target_hours").label("target_hours"),
            hours.label("hours"),
            never_verified.label("never"),
            stale_expression().label("stale"),
            (hours <= cadence_value("target_hours")).label("within_target"),
        )
        # Today's catalogue uses the Binding age rule alone. Measure impact on
        # that unchanged population, rather than silently dropping the new stale rows.
        .where(*open_opportunity_filters(require_recent_verification=False)).cte("visible")
    )
    metrics = [
        func.count().label("visible"),
        func.count().filter(visible.c.never).label("never"),
        func.count().filter(visible.c.stale).label("stale"),
        func.count().filter(visible.c.within_target & ~visible.c.never).label("within"),
        func.max(visible.c.target_hours).label("target_hours"),
        *[
            func.percentile_cont(p).within_group(visible.c.hours).label(label)
            for p, label in ((0.5, "p50"), (0.9, "p90"), (0.99, "p99"))
        ],
    ]
    result = []
    for scope in ("source", "tier"):
        key = visible.c[scope]
        for row in connection.execute(
            select(key.label("key"), *metrics).group_by(key).order_by(key)
        ).mappings():
            result.append({"scope": scope, **row})
    total = connection.execute(select(literal("all").label("key"), *metrics)).mappings().one()
    result.append({"scope": "total", **total})
    return result


def diagnose_stale(connection: Connection | Session) -> list[dict]:
    source = _source_label()
    status = models.Opportunity.destination_facts["status"].astext
    checked = cast(
        models.Opportunity.destination_facts["checked_at"].astext, DateTime(timezone=True)
    )
    three_days_ago = func.now() - timedelta(days=3)
    seven_days_ago = func.now() - timedelta(days=7)
    query = (
        select(
            source,
            *[func.count().filter(status == value).label(value) for value in DESTINATION_STATUSES],
            func.count().filter(status.is_(None)).label("missing"),
            func.count().filter(status.not_in(DESTINATION_STATUSES)).label("other_status"),
            func.count().filter(checked.is_(None)).label("never"),
            func.count().filter(checked > three_days_ago).label("under_3d"),
            func.count().filter(checked.between(seven_days_ago, three_days_ago)).label("3_to_7d"),
            func.count().filter(checked < seven_days_ago).label("over_7d"),
        )
        .where(*open_opportunity_filters(require_recent_verification=False), stale_expression())
        .group_by(source)
        .order_by(source)
    )
    return [dict(row) for row in connection.execute(query).mappings()]


def diagnose_boards(
    connection: Connection | Session, *, limit: int = BOARD_REPORT_LIMIT
) -> list[dict]:
    """Bounded board diagnostics from the same read-only SLO snapshot."""
    opportunity, company, run, source = (
        models.Opportunity,
        models.Company,
        models.CrawlRun,
        models.Source,
    )
    configured = func.lower(company.ats_board_id)
    observed = ats_board_token(opportunity.apply_url, opportunity.primary_source)
    board = func.coalesce(
        observed,
        case((company.ats_type == opportunity.primary_source, configured)),
    )
    cutoff = func.now() - func.make_interval(0, 0, 0, 0, cadence_value("target_hours"))
    verified = verified_expression()
    scope = case(
        (company.ats_board_id.is_(None), "board_removed_or_unconfigured"),
        (company.ats_type.is_distinct_from(opportunity.primary_source), "board_moved"),
        (observed.is_not(None) & (observed != configured), "board_moved"),
        (observed.is_(None), "identity_unknown"),
        else_="current_board",
    )
    affected = (
        select(
            opportunity.primary_source.label("source"),
            opportunity.company_id.label("company"),
            board.label("token"),
            scope.label("scope"),
            func.count().label("outside_target"),
        )
        .outerjoin(company, opportunity.company_id == company.id)
        .where(
            *open_opportunity_filters(require_recent_verification=False),
            opportunity.primary_source.in_(BOARD_SOURCES),
            (verified < cutoff) | verified.is_(None),
        )
        .group_by(opportunity.primary_source, opportunity.company_id, board, scope)
        .cte("affected_boards")
    )
    token = func.lower(run.log["board_token"].astext)
    board_state = run.log["board_state"].astext
    coverage = run.log["coverage"]["status"].astext
    http = run.log["http_status"].astext
    latest = (
        select(
            source.adapter_key.label("source"),
            token.label("token"),
            case(
                (
                    board_state.in_(("ok", "empty", "not_found", "error", "budget_truncated")),
                    board_state,
                ),
                else_="unknown",
            ).label("state"),
            case(
                (run.status.in_(("success", "running", "partial", "failed", "error")), run.status),
                else_="unknown",
            ).label("status"),
            case(
                (coverage.in_(("complete", "partial", "unknown")), coverage),
                else_="unknown",
            ).label("coverage"),
            case(
                (http.in_(("401", "403", "404", "410", "429")), http),
                (http.op("~")(r"^5[0-9]{2}$"), "5xx"),
                else_="unknown",
            ).label("http"),
            run.started_at,
            run.listings_found,
            run.errors,
        )
        .join(source, run.source_id == source.id)
        .where(
            source.adapter_key.in_(BOARD_SOURCES),
            token.is_not(None),
            run.started_at >= func.now() - timedelta(days=30),
        )
        .distinct(source.adapter_key, token)
        .order_by(source.adapter_key, token, run.started_at.desc(), run.id.desc())
        .cte("latest_board_outcome")
    )
    query = (
        select(
            affected.c.source,
            affected.c.company,
            func.dense_rank()
            .over(
                partition_by=(affected.c.source, affected.c.company),
                order_by=affected.c.token,
            )
            .label("board"),
            affected.c.scope,
            affected.c.outside_target,
            func.count().over().label("groups"),
            func.sum(affected.c.outside_target).over().label("all_outside_target"),
            latest.c.state,
            latest.c.status,
            latest.c.coverage,
            latest.c.http,
            latest.c.listings_found,
            latest.c.errors,
            func.floor(func.extract("epoch", func.now() - latest.c.started_at) / 3600).label(
                "outcome_hours"
            ),
        )
        .outerjoin(
            latest, and_(latest.c.source == affected.c.source, latest.c.token == affected.c.token)
        )
        .order_by(
            affected.c.outside_target.desc(),
            affected.c.source,
            affected.c.company,
            affected.c.token,
            affected.c.scope,
        )
        .limit(limit)
    )
    return [dict(row) for row in connection.execute(query).mappings()]


def report_boards(rows: list[dict]) -> None:
    shown = sum(row["outside_target"] for row in rows)
    print(
        f"FRESHNESS BOARDS: groups={rows[0]['groups'] if rows else 0} shown={len(rows)} "
        f"outside_target={rows[0]['all_outside_target'] if rows else 0} shown_outside_target={shown}",
        flush=True,
    )
    for row in rows:
        print(
            f"FRESHNESS BOARD: source={row['source']} company_id={row['company'] or 'unknown'} "
            f"board={row['board']} scope={row['scope']} outside_target={row['outside_target']} "
            f"last_state={row['state'] or 'unknown'} last_run={row['status'] or 'unknown'} "
            f"coverage={row['coverage'] or 'unknown'} http={row['http'] or 'unknown'} "
            f"found={row['listings_found'] if row['listings_found'] is not None else 'unknown'} "
            f"errors={row['errors'] if row['errors'] is not None else 'unknown'} "
            f"outcome_hours={row['outcome_hours'] if row['outcome_hours'] is not None else 'unknown'}",
            flush=True,
        )


def _slo_eligibility(key: str) -> str:
    if key in ROLLING_FEED_SOURCES:
        return " verifiable=no reason=rolling_window"
    if key == "workday":
        return " verifiable=bounded reason=bounded_workday"
    return ""


def report_diagnosis(rows: list[dict]) -> None:
    for row in rows:
        statuses = " ".join(
            f"{key}={row[key]}" for key in (*DESTINATION_STATUSES, "missing", "other_status")
        )
        ages = " ".join(
            f"{label}={row[key]}"
            for key, label in (
                ("never", "never"),
                ("under_3d", "<3d"),
                ("3_to_7d", "3-7d"),
                ("over_7d", ">7d"),
            )
        )
        print(f"FRESHNESS STALE STATUS: source={row['source']} {statuses}", flush=True)
        print(f"FRESHNESS STALE CHECK AGE: source={row['source']} {ages}", flush=True)


def report(rows: list[dict]) -> None:
    source_rows = [row for row in rows if row["scope"] == "source"]
    all_visible = sum(row["visible"] for row in source_rows)
    primary = [row for row in source_rows if row["key"] not in SLO_EXCLUSIONS]
    primary_visible = sum(row["visible"] for row in primary)
    primary_within = sum(row["within"] for row in primary)
    attainment = f"{100 * primary_within / primary_visible:.2f}%" if primary_visible else "n/a"
    print(
        f"FRESHNESS PRIMARY SLO: all_visible={all_visible} verifiable_visible={primary_visible} "
        f"excluded={all_visible - primary_visible} within={primary_within} within_target={attainment}",
        flush=True,
    )
    for row in rows:
        count = row["visible"]
        if row["scope"] in {"source", "total"}:
            print(
                f"FRESHNESS IMPACT: {row['scope']}={row['key']} currently_visible={count} "
                f"would_be_hidden_or_stale={row['stale']} remaining_visible={count - row['stale']}",
                flush=True,
            )
        if row["scope"] == "total":
            continue
        pct = 100.0 * row["within"] / count if count else 0.0
        quantiles = " ".join(
            f"{key}_hours={float(row[key]):.2f}" if row[key] is not None else f"{key}_hours=unknown"
            for key in ("p50", "p90", "p99")
        )
        print(
            f"FRESHNESS SLO: {row['scope']}={row['key']} visible={count} never={row['never']} "
            f"stale={row['stale']} target_hours={row['target_hours']} within_target={pct:.2f}% {quantiles}"
            f"{_slo_eligibility(row['key']) if row['scope'] == 'source' else ''}",
            flush=True,
        )
    present = {row["key"] for row in rows if row["scope"] == "source"}
    for key in sorted(SOURCE_CADENCE.keys() - present):
        print(
            f"FRESHNESS SLO: source={key} visible=0 within_target=n/a{_slo_eligibility(key)}",
            flush=True,
        )
        print(
            f"FRESHNESS IMPACT: source={key} currently_visible=0 would_be_hidden_or_stale=0 remaining_visible=0",
            flush=True,
        )
    tiers = {row["key"] for row in rows if row["scope"] == "tier"}
    for key in sorted({1, 2, 3} - tiers):
        print(f"FRESHNESS SLO: tier={key} visible=0 within_target=n/a", flush=True)


def main(*, diagnose: bool = False, board_limit: int = BOARD_REPORT_LIMIT) -> None:
    engine = None
    try:
        engine = make_engine()
        with engine.connect() as connection, connection.begin():
            # Must precede every SELECT. Both source and tier share one snapshot.
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout = '120s'"))
            rows = measure(connection)
            diagnosis = diagnose_stale(connection) if diagnose else []
            boards = diagnose_boards(connection, limit=board_limit) if diagnose else []
        report(rows)
        if diagnose:
            report_diagnosis(diagnosis)
            report_boards(boards)
    except SQLAlchemyError:
        print("FRESHNESS SLO: unavailable errors=1", flush=True)
        raise SystemExit(1) from None
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Break down stale listings and out-of-target ATS boards.",
    )
    parser.add_argument("--board-limit", type=int, default=BOARD_REPORT_LIMIT)
    args = parser.parse_args()
    if not 1 <= args.board_limit <= MAX_BOARD_REPORT_LIMIT:
        parser.error(f"--board-limit must be between 1 and {MAX_BOARD_REPORT_LIMIT}")
    main(diagnose=args.diagnose, board_limit=args.board_limit)
