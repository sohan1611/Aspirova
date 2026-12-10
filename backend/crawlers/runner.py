"""Crawl runner: for each enabled source at a given tier, crawl every
company it covers, with per-source isolation (Doc 04 sec 7 - one failing
board never aborts the batch) and change detection (Doc 04 sec 6) gating
the expensive parse/dedup work. Invoked by GitHub Actions cron, NEVER by
the API process (Doc 02 sec 3.3 hard rule).

ATS boards are prefetched concurrently, then ingested with bounded workers
and one session per board. Boards sharing company or listing keys run in
order within a group. The main thread owns dispatch, budgets and summaries;
crawl_jobs remains unused.
"""

import argparse
import hashlib
import os
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, TextIO

from sqlalchemy import Select, func, inspect, select, update
from sqlalchemy.orm import Session

from core import models
from core.adapters import RawListing
from core.db import make_engine, verify_connection_guards
from core.listing_safety import without_manual_override, without_safety_flag
from crawlers import watchdog
from crawlers.amazon import AmazonAdapter
from crawlers.arbeitnow import ArbeitnowAdapter
from crawlers.ashby import AshbyAdapter
from crawlers.board_state import board_outcome
from crawlers.devfolio import DevfolioAdapter
from crawlers.devpost import DevpostAdapter
from crawlers.greenhouse import GreenhouseAdapter
from crawlers.github_lists import GithubListsAdapter
from crawlers.meity import MeityCareersAdapter
from crawlers.nic_dii import NicDiiAdapter
from crawlers.drdo import DrdoAdapter
from crawlers.nec import NecInternshipsAdapter
from crawlers.isro import IsroAdapter
from crawlers.hackerearth import HackerEarthAdapter
from crawlers.himalayas import HimalayasAdapter
from crawlers.jobicy import JobicyAdapter
from crawlers.recruitee import RecruiteeAdapter
from crawlers.workable import WorkableAdapter
from crawlers.keka import KekaAdapter
from crawlers.lever import LeverAdapter
from crawlers.remoteok import RemoteOkAdapter
from crawlers.smartrecruiters import SmartRecruitersAdapter
from crawlers.unstop import UnstopAdapter
from crawlers.workday import WorkdayAdapter
from pipeline.company_resolution import resolve_company
from pipeline.expire import FULL_INVENTORY_SOURCES
from pipeline.ingest import (
    claim_legacy_raw_listings,
    ingest_one,
    load_board_state,
    load_source_raw_listings,
)
from pipeline.retirement import (
    GOVERNMENT_NOTICE_SOURCES,
    ROLLING_WINDOW_SOURCES,
    meta_without_closed_reason,
    reopen_government_extension,
)
from pipeline.revalidate import PROGRAMME_PATHS, notify_changed
from core.freshness import age_stale_expression, verification_stale_expression
from scripts.match_prestige import match_prestige

# adapter_key (sources.adapter_key, companies.ats_type - same string, Doc
# 04 sec 11) -> adapter class, for the per-company ATS sources. Adding a
# source is adding one entry here plus an adapter module; the crawl/ingest
# pipeline itself never changes (Doc 02 sec 3.3, Doc 04 sec 3).
ATS_ADAPTERS: dict[str, type] = {
    "amazon": AmazonAdapter,
    "greenhouse": GreenhouseAdapter,
    "recruitee": RecruiteeAdapter,
    "workable": WorkableAdapter,
    "keka": KekaAdapter,
    "lever": LeverAdapter,
    "ashby": AshbyAdapter,
    "smartrecruiters": SmartRecruitersAdapter,
    "workday": WorkdayAdapter,
}

# adapter_key -> adapter class, for aggregator sources (Doc 04 sec 1: a
# secondary, best-effort tier - never the foundation). Unlike an ATS
# source, one fetch spans many different companies (crawl_aggregator
# below), so these are dispatched separately from ATS_ADAPTERS.
AGGREGATOR_ADAPTERS: dict[str, type] = {
    "arbeitnow": ArbeitnowAdapter,
    "devfolio": DevfolioAdapter,
    "devpost": DevpostAdapter,
    "hackerearth": HackerEarthAdapter,
    "himalayas": HimalayasAdapter,
    "jobicy": JobicyAdapter,
    "remoteok": RemoteOkAdapter,
    "unstop": UnstopAdapter,
    "github_lists": GithubListsAdapter,
    "meity_careers": MeityCareersAdapter,
    "nic_dii": NicDiiAdapter,
    "drdo": DrdoAdapter,
    "nec_internships": NecInternshipsAdapter,
    "isro": IsroAdapter,
}

ATS_FETCH_MAX_WORKERS = 10
DEFAULT_ATS_INGEST_WORKERS = 4
# Production has max_connections=60 (infra/db/provision.sh); the API can use
# 40 during an overlapping Render deploy. Leave headroom for other clients.
MAX_ATS_INGEST_WORKERS = 6
DEFAULT_AGGREGATOR_MAX_SECONDS = 7200.0
# Per-source aggregator budget. The group ceiling remains a separate hang
# backstop; it must not turn back into the shared pool that let Unstop consume
# every aggregator minute and starve Devpost/RemoteOK.
DEFAULT_AGGREGATOR_GROUP_MAX_SECONDS = 8700.0
DEFAULT_AGGREGATOR_SOURCE_RESERVE_SECONDS = 300.0
# Per-source seconds held back for aggregators still waiting behind the current
# crawl. Values are production max runtimes rounded up with headroom; the
# default covers future adapters without overcharging known fast sources.
AGGREGATOR_SOURCE_RESERVE_SECONDS: dict[str, float] = {
    "arbeitnow": 200.0,
    # One robots-checked page read per open hackathon for its exact cutoff:
    # 64 hackathons took 165 s of fetch on 2026-12-10 (was ~130 s end to end).
    "devpost": 300.0,
    "hackerearth": 60.0,
    "himalayas": 1100.0,
    "jobicy": 60.0,
    "github_lists": 300.0,
    "meity_careers": 240.0,
    "nic_dii": 120.0,
    "drdo": 180.0,
    "nec_internships": 300.0,
    "isro": 600.0,
    "remoteok": 300.0,
    "unstop": 1200.0,
}
# Soft wall-clock budget for the WHOLE ATS phase (prefetch + ingest), armed
# before the prefetch below. This is no longer an Actions-minute rationing
# guard; the public repo gets standard runners without the old private-repo
# included-minutes ceiling. Keep it under the workflow's ATS step cap only so a
# genuine hang exits cleanly, commits work, and lets aggregator + tail steps run
# instead of being SIGKILL'd at the hard cap. Env-tunable
# (CRAWLER_ATS_MAX_SECONDS).
#
# The gap between this soft budget and the ATS step timeout must exceed the
# SLOWEST SINGLE BOARD, because the deadline only gates whether a board may
# START; in-flight boards finish side by side, so the gap covers the slowest
# single board, not their sum. With a 7200s budget and 150-minute step timeout,
# that gap remains 30 minutes.
DEFAULT_ATS_MAX_SECONDS = 7200.0
_STOP_REQUESTED = threading.Event()
_OUTPUT_LOCK = threading.Lock()


def _emit(text: str, *, stream: TextIO | None = None) -> None:
    with _OUTPUT_LOCK:
        output = stream if stream is not None else sys.stdout
        output.write(text + "\n")
        output.flush()


_FULL_LIST_SOURCE_KEYS = {
    "ashby",
    "greenhouse",
    "keka",
    "lever",
    "recruitee",
    "workable",
}


@dataclass(frozen=True)
class _TruncationEvent:
    source: str
    elapsed_seconds: float
    budget_seconds: float


def _format_seconds(seconds: float) -> str:
    return f"{max(seconds, 0.0):.1f}"


def _truncation_line(event: _TruncationEvent) -> str:
    return (
        f"TRUNCATED: {event.source} stopped early after "
        f"{_format_seconds(event.elapsed_seconds)}s "
        f"(budget {_format_seconds(event.budget_seconds)}s)"
    )


def _print_truncation(event: _TruncationEvent) -> None:
    _emit(_truncation_line(event))


def _print_truncation_summary(events: list[_TruncationEvent]) -> None:
    if not events:
        _emit("TRUNCATION SUMMARY: no sources truncated")
        return

    _emit("TRUNCATION SUMMARY: truncated sources:")
    for event in events:
        _emit(
            "  - "
            f"{event.source}: after {_format_seconds(event.elapsed_seconds)}s "
            f"(budget {_format_seconds(event.budget_seconds)}s)",
        )


def _coerce_non_negative_int(value: object) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(parsed, 0)


def _coverage_record(
    *,
    fetched: int,
    mode: str,
    status: str,
    expected_total: int | None = None,
    note: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "fetched": max(int(fetched), 0),
        "expected_total": expected_total,
        "mode": mode,
        "status": status,
    }
    if note:
        record["note"] = note
    if details:
        record["details"] = details
    return record


def _coverage_from_adapter(
    adapter: object,
    source_key: str,
    fetched: int,
    *,
    health: str,
    stopped_early: bool = False,
    board_name: str | None = None,
    force_incomplete: bool = False,
    incomplete_note: str | None = None,
) -> dict[str, Any]:
    coverage_method = getattr(adapter, "coverage", None)
    if callable(coverage_method):
        try:
            raw_coverage = coverage_method()
        except Exception as exc:
            return _coverage_record(
                fetched=fetched,
                mode="unknown",
                status="unknown",
                note=f"coverage metadata unavailable: {type(exc).__name__}",
            )
        if isinstance(raw_coverage, dict):
            expected_total = _coerce_non_negative_int(raw_coverage.get("expected_total"))
            mode = str(
                raw_coverage.get("mode")
                or ("declared_total" if expected_total is not None else "unknown")
            )
            note = raw_coverage.get("note")
            details = raw_coverage.get("details")
            status = raw_coverage.get("status")
            if expected_total is not None:
                status = status or (
                    "complete"
                    if health == "ok" and not stopped_early and fetched >= expected_total
                    else "partial"
                )
            else:
                status = status or "unknown"
                note = note or "source declares no total"
            if stopped_early or force_incomplete or health in {"broken", "degraded"}:
                status = "partial"
            return _coverage_record(
                fetched=fetched,
                expected_total=expected_total,
                mode=mode,
                status=str(status),
                note=str(note) if note else None,
                details=details if isinstance(details, dict) else None,
            )

    if source_key in _FULL_LIST_SOURCE_KEYS:
        complete = health == "ok" and not stopped_early and not force_incomplete
        board_label = board_name or source_key
        details: dict[str, Any] = {
            "boards_total": 1,
            "boards_complete": 1 if complete else 0,
            "incomplete_boards": [] if complete else [board_label],
        }
        if incomplete_note and not complete:
            details["incomplete_reasons"] = {board_label: incomplete_note}

        if complete:
            return _coverage_record(
                fetched=fetched,
                mode="full_list",
                status="complete",
                note="full-list board returned its complete set",
                details=details,
            )
        return _coverage_record(
            fetched=fetched,
            mode="full_list",
            status="partial",
            note=incomplete_note or "full-list board did not complete cleanly",
            details=details,
        )

    return _coverage_record(
        fetched=fetched,
        mode="unknown",
        status="unknown",
        note="source declares no total",
    )


def _log_with_coverage(
    base_log: dict[str, Any],
    coverage: dict[str, Any],
    failure_reason: str | None = None,
) -> dict[str, Any]:
    log = dict(base_log)
    log["coverage"] = coverage
    log["coverage_fetched"] = coverage["fetched"]
    log["coverage_expected_total"] = coverage["expected_total"]
    log["coverage_mode"] = coverage["mode"]
    log["coverage_status"] = coverage["status"]
    if coverage.get("note"):
        log["coverage_note"] = coverage["note"]
    # Persisted so a failure is still diagnosable after the workflow log
    # ages out - crawl_runs is the durable record, CI logs are not.
    if failure_reason:
        log["failure_reason"] = failure_reason
    return log


def _record_crawl_run(
    session: Session,
    *,
    source_id: int,
    tier: int | None,
    started_at: datetime,
    status: str,
    listings_found: int,
    new_opps: int,
    errors: int,
    log: dict[str, Any],
    run: models.CrawlRun | None = None,
) -> None:
    if run is not None:
        run.finished_at = datetime.now(timezone.utc)
        run.status = status
        run.listings_found = listings_found
        run.new_opps = new_opps
        run.errors = errors
        run.log = log
        return
    session.add(
        models.CrawlRun(
            source_id=source_id,
            tier=tier,
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            status=status,
            listings_found=listings_found,
            new_opps=new_opps,
            errors=errors,
            log=log,
        )
    )


def _begin_freshness_run(
    session: Session, source_id: int, tier: int | None, started_at: datetime, log: dict
) -> models.CrawlRun:
    run = models.CrawlRun(
        source_id=source_id, tier=tier, started_at=started_at, status="running", log=log
    )
    session.add(run)
    session.commit()
    return run


def _merge_coverage(records: list[dict[str, Any]]) -> dict[str, Any]:
    fetched = sum(int(record.get("fetched") or 0) for record in records)
    if records and all(record.get("mode") == "full_list" for record in records):
        boards_total = 0
        boards_complete = 0
        incomplete_boards: list[str] = []
        for record in records:
            details = record.get("details") if isinstance(record.get("details"), dict) else {}
            record_boards_total = _coerce_non_negative_int(details.get("boards_total")) or 1
            record_boards_complete = _coerce_non_negative_int(details.get("boards_complete"))
            if record_boards_complete is None:
                record_boards_complete = (
                    record_boards_total if record.get("status") == "complete" else 0
                )
            boards_total += record_boards_total
            boards_complete += min(record_boards_complete, record_boards_total)

            record_incomplete = details.get("incomplete_boards")
            if isinstance(record_incomplete, list):
                incomplete_boards.extend(str(board) for board in record_incomplete)

        incomplete_boards = list(dict.fromkeys(incomplete_boards))
        status = "complete" if boards_total > 0 and boards_complete == boards_total else "partial"
        return _coverage_record(
            fetched=fetched,
            mode="full_list",
            status=status,
            note=(
                "full-list source returned its complete set"
                if status == "complete"
                else "full-list source did not complete every board"
            ),
            details={
                "boards_total": boards_total,
                "boards_complete": boards_complete,
                "incomplete_boards": incomplete_boards,
            },
        )

    expected_totals = [_coerce_non_negative_int(record.get("expected_total")) for record in records]
    if records and all(expected_total is not None for expected_total in expected_totals):
        expected_total = sum(expected_total or 0 for expected_total in expected_totals)
        status = "complete" if expected_total == 0 or fetched >= expected_total else "partial"
        return _coverage_record(
            fetched=fetched,
            expected_total=expected_total,
            mode="declared_total",
            status=status,
            note=next(
                (str(record["note"]) for record in records if record.get("note")),
                None,
            ),
        )

    known_statuses = {"complete", "partial"}
    if records and all(record.get("status") in known_statuses for record in records):
        status = (
            "partial"
            if any(record.get("status") == "partial" for record in records)
            else "complete"
        )
        modes = {str(record.get("mode") or "unknown") for record in records}
        details = records[0].get("details") if len(records) == 1 else None
        return _coverage_record(
            fetched=fetched,
            mode=modes.pop() if len(modes) == 1 else "unknown",
            status=status,
            note=next(
                (str(record["note"]) for record in records if record.get("note")),
                None,
            ),
            details=details if isinstance(details, dict) else None,
        )

    note = next(
        (
            str(record["note"])
            for record in records
            if record.get("status") == "unknown" and record.get("note")
        ),
        "source declares no total",
    )
    return _coverage_record(
        fetched=fetched,
        mode="unknown",
        status="unknown",
        note=note,
    )


def _coverage_line(source_key: str, coverage: dict[str, Any]) -> str:
    fetched = int(coverage.get("fetched") or 0)
    expected_total = _coerce_non_negative_int(coverage.get("expected_total"))
    mode = coverage.get("mode")
    status = coverage.get("status")
    note = str(coverage.get("note") or "source declares no total")

    if mode == "full_list":
        details = coverage.get("details") if isinstance(coverage.get("details"), dict) else {}
        boards_total = _coerce_non_negative_int(details.get("boards_total"))
        boards_complete = _coerce_non_negative_int(details.get("boards_complete"))
        incomplete_boards = details.get("incomplete_boards")
        if boards_total is not None and boards_complete is not None:
            line = (
                f"COVERAGE: {source_key} {fetched} "
                f"(full-list, {boards_complete}/{boards_total} boards complete"
            )
            if status == "partial" and isinstance(incomplete_boards, list):
                incomplete_text = ", ".join(str(board) for board in incomplete_boards)
                if incomplete_text:
                    line += f"; incomplete: {incomplete_text}"
            return f"{line})"
        if status == "complete":
            return f"COVERAGE: {source_key} {fetched} (full-list, complete)"
        if status == "partial":
            return f"COVERAGE: {source_key} {fetched} (full-list, partial - {note})"

    if mode == "bounded_window":
        details = coverage.get("details") if isinstance(coverage.get("details"), dict) else {}
        raw_fetched = _coerce_non_negative_int(
            details.get("window_raw_fetched") or details.get("raw_count")
        )
        raw_expected = _coerce_non_negative_int(details.get("window_raw_expected"))
        catalogue_total = _coerce_non_negative_int(details.get("catalogue_total"))
        # "complete" here means the window was read, not the source catalogue.
        status_text = "window complete" if status == "complete" else str(status or "unknown")
        if status == "partial":
            status_text = f"partial - {note}"

        if raw_fetched is not None and raw_expected is not None:
            line = (
                f"COVERAGE: {source_key} {fetched} kept from "
                f"{raw_fetched}/{raw_expected} raw window ({status_text}"
            )
        else:
            line = f"COVERAGE: {source_key} {fetched} (bounded-window, {status_text}"
        if catalogue_total is not None:
            line += f"; catalogue total {catalogue_total}"
        return f"{line})"

    if mode == "government_notices" and expected_total is not None:
        # The denominator is notices on the official board; most are closed or
        # not student roles. "0/198 (0%)" read as zero coverage.
        details = coverage.get("details") if isinstance(coverage.get("details"), dict) else {}
        skipped = [
            f"{_coerce_non_negative_int(details.get(key)) or 0} {label}"
            for key, label in (
                ("skipped_closed", "closed"),
                ("skipped_irrelevant", "not student roles"),
                ("duplicates", "duplicates"),
            )
        ]
        return (
            f"COVERAGE: {source_key} {fetched} kept of {expected_total} board notices "
            f"({status or 'unknown'}; skipped {', '.join(skipped)})"
        )

    if expected_total is not None:
        percentage = 100.0 if expected_total == 0 else (fetched / expected_total) * 100.0
        percentage_text = f"{percentage:.0f}%" if percentage.is_integer() else f"{percentage:.1f}%"
        return f"COVERAGE: {source_key} {fetched}/{expected_total} ({percentage_text})"

    if status in {"complete", "partial"}:
        return f"COVERAGE: {source_key} {fetched} ({status} - {note})"

    return f"COVERAGE: {source_key} {fetched}/? (UNKNOWN - {note})"


def _print_coverage_summary(coverage_by_source: dict[str, list[dict[str, Any]]]) -> None:
    if not coverage_by_source:
        _emit("COVERAGE: none/? (UNKNOWN - no sources crawled)")
        return

    for source_key, records in coverage_by_source.items():
        _emit(_coverage_line(source_key, _merge_coverage(records)))


def _order_ats_jobs(
    jobs: list["_AtsJob"],
    last_crawled_by_board: dict[tuple[int, str], datetime],
) -> list["_AtsJob"]:
    _stalest_first = datetime.min.replace(tzinfo=timezone.utc)

    def board_sort_key(job: "_AtsJob") -> tuple[datetime, int]:
        return (
            last_crawled_by_board.get((job.source_id, job.board_token), _stalest_first),
            -job.company_id,
        )

    jobs_by_source: dict[int, list["_AtsJob"]] = {}
    for job in jobs:
        jobs_by_source.setdefault(job.source_id, []).append(job)

    for source_jobs in jobs_by_source.values():
        source_jobs.sort(key=board_sort_key)

    # Keep never-crawled boards first within each source, then crawl that
    # source's stalest boards. Interleave sources by their own stalest board so
    # one high-cardinality adapter (Greenhouse/Ashby) cannot consume the whole
    # ATS budget before a one-board source such as Amazon gets a turn.
    # source_id is the final tie-break and is NOT cosmetic: adapter_key is not
    # unique per source, so two sources sharing a stalest timestamp AND an
    # adapter_key tie completely, and a stable sort then falls back to dict
    # insertion order - i.e. the order rows came out of the database. That makes
    # the crawl order vary between runs, which is how starvation becomes
    # intermittent instead of fixed. source_id is unique, so this is total.
    source_order = sorted(
        jobs_by_source,
        key=lambda source_id: (
            board_sort_key(jobs_by_source[source_id][0])[0],
            jobs_by_source[source_id][0].adapter_key,
            source_id,
        ),
    )

    ordered: list[_AtsJob] = []
    while any(jobs_by_source[source_id] for source_id in source_order):
        for source_id in source_order:
            if jobs_by_source[source_id]:
                ordered.append(jobs_by_source[source_id].pop(0))
    return ordered


def _order_aggregator_jobs(
    jobs: list[tuple[int, str]],
    last_crawled_by_source: dict[int, datetime],
) -> list[tuple[int, str]]:
    _stalest_first = datetime.min.replace(tzinfo=timezone.utc)

    # Crawl aggregators stalest-first as a safety net. This used to be
    # load-bearing because the aggregator phase had one shared budget; Unstop
    # exhausted it and left Devpost/RemoteOK untouched for 11 days. Per-source
    # budgets below remove that starvation path, but stale-first remains the
    # right order when a source is behind.
    return sorted(
        jobs,
        key=lambda job: (
            last_crawled_by_source.get(job[0], _stalest_first),
            job[1] == "remoteok",
            job[1],
        ),
    )


def _aggregator_reserve_seconds(adapter_key: str) -> float:
    return AGGREGATOR_SOURCE_RESERVE_SECONDS.get(
        adapter_key, DEFAULT_AGGREGATOR_SOURCE_RESERVE_SECONDS
    )


def _aggregator_waiting_reserve_seconds(jobs: list[tuple[int, str]]) -> float:
    return sum(_aggregator_reserve_seconds(adapter_key) for _source_id, adapter_key in jobs)


@dataclass(frozen=True)
class _AtsJob:
    company_id: int
    source_id: int
    company_slug: str
    adapter_key: str
    board_token: str
    company_name: str
    previously_had_listings: bool = False


@dataclass(frozen=True)
class _PrefetchedBoard:
    listings: list[RawListing]
    health: str
    coverage: dict[str, Any] | None = None


@dataclass(frozen=True)
class _AtsBoardOutcome:
    result: dict[str, Any] | None
    changed_slugs: set[str]


def _ats_ingest_groups(
    jobs: list[_AtsJob], prefetched_boards: dict[str, _PrefetchedBoard]
) -> list[int]:
    """Group conflicting boards; each group's id is its earliest position."""
    parents = list(range(len(jobs)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left, right = root(left), root(right)
        parents[max(left, right)] = min(left, right)

    company_owner: dict[int, int] = {}
    board_owner: dict[tuple[int, str], int] = {}
    listing_owner: dict[tuple[int, str], int] = {}
    for position, job in enumerate(jobs):
        union(position, company_owner.setdefault(job.company_id, position))
        union(position, board_owner.setdefault((job.source_id, job.board_token), position))
        prefetched = prefetched_boards.get(job.company_slug)
        if prefetched is not None:
            for raw in prefetched.listings:
                union(
                    position, listing_owner.setdefault((job.source_id, raw.external_id), position)
                )
    return [root(position) for position in range(len(jobs))]


def _ingest_ats_board(
    engine,
    job: _AtsJob,
    prefetched: _PrefetchedBoard,
    should_stop: Callable[[], bool] | None,
) -> _AtsBoardOutcome:
    changed_slugs: set[str] = set()
    try:
        # BoardState holds ORM objects across batch commits; expiration would
        # add a lazy-reload round trip on the next listing touching each row.
        with Session(engine, expire_on_commit=False) as session:
            try:
                source = session.get(models.Source, job.source_id)
                company = session.scalar(
                    select(models.Company).where(models.Company.slug == job.company_slug)
                )
                result = crawl_company_board(
                    session,
                    source,
                    company,
                    ATS_ADAPTERS[job.adapter_key],
                    prefetched=prefetched.listings,
                    prefetched_health=prefetched.health,
                    prefetched_coverage=prefetched.coverage,
                    should_stop=should_stop,
                    changed_slugs=changed_slugs,
                )
            except Exception:
                try:
                    session.rollback()
                except Exception:
                    pass
                raise
    except Exception as exc:
        # Last-resort isolation includes session setup/teardown failures and
        # preserves slugs committed before an unexpected board exception.
        _emit(f"ERROR: {job.company_slug} crawl raised unexpectedly: {exc}")
        return _AtsBoardOutcome(None, changed_slugs)
    return _AtsBoardOutcome(result, changed_slugs)


def _state_has_previous_listings(state: object | None) -> bool:
    return bool(getattr(state, "last_content_hash", None))


def _fetch_with_zero_retry(
    adapter: Any,
    *,
    activity: str,
    retry_empty_once: bool,
) -> tuple[list[RawListing], str, bool]:
    raw_listings = list(adapter.fetch())
    health = adapter.health()
    retried_empty = False
    if (
        retry_empty_once
        and not raw_listings
        and health == "ok"
        and getattr(adapter, "last_board_state", None) != "ok"
    ):
        retried_empty = True
        watchdog.beat(f"{activity}:zero-retry-start")
        raw_listings = list(adapter.fetch())
        health = adapter.health()
        watchdog.beat(f"{activity}:zero-retry-fetched")
    return raw_listings, health, retried_empty and not raw_listings and health == "ok"


def _board_fingerprint(raw_listings: list) -> str:
    """Cheap aggregate hash over a board's listings - if unchanged since the
    last crawl, downstream parse/dedup/enrich is skipped entirely (Doc 04
    sec 6, the core cost lever)."""
    parts = sorted(f"{r.external_id}:{r.content_hash}" for r in raw_listings)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _is_stop_requested(
    should_stop: Callable[[], bool] | None, deadline_monotonic: float | None = None
) -> bool:
    if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
        return True
    return should_stop() if should_stop is not None else False


def _configured_aggregator_max_seconds() -> float:
    raw_value = os.getenv("AGGREGATOR_MAX_SECONDS")
    if raw_value is None:
        return DEFAULT_AGGREGATOR_MAX_SECONDS

    try:
        max_seconds = float(raw_value)
    except ValueError:
        _emit(
            "WARNING: AGGREGATOR_MAX_SECONDS must be a number; "
            f"using {DEFAULT_AGGREGATOR_MAX_SECONDS:.0f} seconds",
        )
        return DEFAULT_AGGREGATOR_MAX_SECONDS

    return max(0.0, max_seconds)


def _configured_aggregator_group_max_seconds() -> float:
    raw_value = os.getenv("AGGREGATOR_GROUP_MAX_SECONDS")
    if raw_value is None:
        return DEFAULT_AGGREGATOR_GROUP_MAX_SECONDS

    try:
        max_seconds = float(raw_value)
    except ValueError:
        _emit(
            "WARNING: AGGREGATOR_GROUP_MAX_SECONDS must be a number; "
            f"using {DEFAULT_AGGREGATOR_GROUP_MAX_SECONDS:.0f} seconds",
        )
        return DEFAULT_AGGREGATOR_GROUP_MAX_SECONDS

    return max(0.0, max_seconds)


def _configured_ats_max_seconds() -> float:
    raw_value = os.getenv("CRAWLER_ATS_MAX_SECONDS")
    if raw_value is None:
        return DEFAULT_ATS_MAX_SECONDS

    try:
        max_seconds = float(raw_value)
    except ValueError:
        _emit(
            "WARNING: CRAWLER_ATS_MAX_SECONDS must be a number; "
            f"using {DEFAULT_ATS_MAX_SECONDS:.0f} seconds",
        )
        return DEFAULT_ATS_MAX_SECONDS

    return max(0.0, max_seconds)


def _configured_ats_ingest_workers() -> int:
    raw_value = os.getenv("CRAWLER_ATS_INGEST_WORKERS")
    if raw_value is None:
        return DEFAULT_ATS_INGEST_WORKERS
    try:
        workers = int(raw_value)
    except ValueError:
        _emit("WARNING: CRAWLER_ATS_INGEST_WORKERS must be an integer; using 4 workers")
        return DEFAULT_ATS_INGEST_WORKERS
    return max(1, min(workers, MAX_ATS_INGEST_WORKERS))


def _fetch_company_board(
    job: _AtsJob, should_stop: Callable[[], bool] | None = None
) -> _PrefetchedBoard | None:
    """Fetch one ATS board without opening a database session."""
    if _is_stop_requested(should_stop):
        return None

    activity = f"{job.adapter_key}:{job.board_token}"
    watchdog.beat(f"{activity}:fetch-start")
    adapter = ATS_ADAPTERS[job.adapter_key](
        board_token=job.board_token,
        company_name=job.company_name,
    )
    if _is_stop_requested(should_stop):
        return None

    try:
        listings, health, empty_after_retry = _fetch_with_zero_retry(
            adapter,
            activity=activity,
            retry_empty_once=job.previously_had_listings,
        )
    except Exception as exc:
        # Persist an error run through the normal ingest path, rather than
        # dropping the run and accidentally preserving a dead-board streak.
        _emit(f"ERROR: {activity} fetch failed: {type(exc).__name__}: {exc}")
        adapter.last_board_state = "error"
        listings, health, empty_after_retry = [], "degraded", False
    watchdog.beat(f"{activity}:fetched")
    return _PrefetchedBoard(
        listings=listings,
        health=health,
        coverage={
            **_coverage_from_adapter(
                adapter,
                getattr(adapter, "source_slug", job.adapter_key),
                len(listings),
                health=health,
                board_name=job.board_token,
                force_incomplete=empty_after_retry,
                incomplete_note=(
                    "previously populated board returned zero listings after one retry"
                    if empty_after_retry
                    else None
                ),
            ),
            "board_outcome": board_outcome(adapter),
        },
    )


def _prefetch_ats_boards(
    ats_jobs: list[_AtsJob], should_stop: Callable[[], bool] | None = None
) -> dict[str, _PrefetchedBoard]:
    """Fetch ATS boards concurrently without database sessions in fetch
    workers. A failed board is logged and omitted so it cannot abort
    other boards' fetches or trigger a retry during ingestion.
    """
    if not ats_jobs or _is_stop_requested(should_stop):
        return {}

    prefetched: dict[str, _PrefetchedBoard] = {}
    max_workers = min(ATS_FETCH_MAX_WORKERS, len(ats_jobs))
    jobs = iter(ats_jobs)
    executor = ThreadPoolExecutor(max_workers=max_workers)
    future_to_job = {}

    def submit_next() -> bool:
        if _is_stop_requested(should_stop):
            return False
        try:
            job = next(jobs)
        except StopIteration:
            return False
        future_to_job[executor.submit(_fetch_company_board, job, should_stop)] = job
        return True

    stopped = False
    try:
        for _ in range(max_workers):
            if not submit_next():
                break

        while future_to_job:
            completed, _ = wait(
                future_to_job,
                timeout=0.25,
                return_when=FIRST_COMPLETED,
            )
            for future in completed:
                job = future_to_job.pop(future)
                try:
                    board = future.result()
                    if board is not None:
                        prefetched[job.company_slug] = board
                except Exception as exc:
                    _emit(
                        f"ERROR: {job.company_slug} fetch failed: {type(exc).__name__}: {exc}",
                    )

            stopped = _is_stop_requested(should_stop)
            if stopped:
                break
            while len(future_to_job) < max_workers and submit_next():
                pass
    finally:
        stopped = stopped or _is_stop_requested(should_stop)
        if stopped:
            for future in future_to_job:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
        else:
            executor.shutdown(wait=True)

    return prefetched


def crawl_company_board(
    session: Session,
    source: models.Source,
    company: models.Company,
    adapter_class: type,
    prefetched: list[RawListing] | None = None,
    prefetched_health: str | None = None,
    prefetched_coverage: dict[str, Any] | None = None,
    should_stop: Callable[[], bool] | None = None,
    changed_slugs: set[str] | None = None,
) -> dict:
    """Crawl one company's board on the given ATS. Never raises - every
    failure mode, including a dropped DB connection mid-crawl, is caught
    and reflected in the returned result, so one broken board cannot abort
    the batch (Doc 04 sec 7).

    Plain values are captured up front rather than re-read from the ORM
    objects after a rollback: a rollback expires SQLAlchemy instances, and
    touching an expired attribute triggers a lazy-reload query - which can
    itself fail if the connection is the thing that broke, raising OUTSIDE
    any try/except and aborting the whole batch. Confirmed live: a transient
    connection drop during one company's crawl took down the entire
    12-company run before this fix.
    """
    source_id = source.id
    tier = source.crawl_tier
    source_label = getattr(source, "adapter_key", getattr(adapter_class, "source_slug", "unknown"))
    board_token = company.ats_board_id
    company_name = company.name
    company_slug = company.slug
    activity = f"{source_label}:{board_token}"

    started_at = datetime.now(timezone.utc)
    result = {
        "listings_found": 0,
        "new_opps": 0,
        "errors": 0,
        "status": "success",
        "changed_slugs": 0,
        "coverage": _coverage_record(
            fetched=0,
            mode="unknown",
            status="unknown",
            note="fetch did not complete",
        ),
    }
    run_changed_slugs = changed_slugs if changed_slugs is not None else set()
    committed_changed_slugs: set[str] = set()
    outcome = {"board_state": "error", "http_status": None}
    crawl_run = None

    try:
        crawl_run = _begin_freshness_run(
            session, source_id, tier, started_at, {"board_token": board_token}
        )
        adapter = adapter_class(board_token=board_token, company_name=company_name)
        state = session.scalar(
            select(models.SourceState).where(
                models.SourceState.source_id == source_id,
                models.SourceState.page_key == board_token,
            )
        )
        empty_after_retry = False
        if prefetched is None:
            had_listings = _state_has_previous_listings(state)
            session.commit()
            watchdog.beat(f"{activity}:fetch-start")
            raw_listings, health, empty_after_retry = _fetch_with_zero_retry(
                adapter,
                activity=activity,
                retry_empty_once=had_listings,
            )
            watchdog.beat(f"{activity}:fetched")
        else:
            raw_listings = prefetched
            health = prefetched_health if prefetched_health is not None else adapter.health()
        outcome = (
            prefetched_coverage.get("board_outcome", outcome)
            if prefetched is not None and prefetched_coverage
            else board_outcome(adapter)
        )
        result["listings_found"] = len(raw_listings)
        board_external_ids = [raw.external_id for raw in raw_listings]

        if health in {"broken", "degraded"}:
            result["status"] = "partial"

        fingerprint = _board_fingerprint(raw_listings) if raw_listings else None
        stopped_early = _is_stop_requested(should_stop)
        if stopped_early:
            result["status"] = "partial"
        coverage = prefetched_coverage or _coverage_from_adapter(
            adapter,
            str(source_label),
            result["listings_found"],
            health=health,
            stopped_early=stopped_early,
            board_name=board_token,
            force_incomplete=empty_after_retry,
            incomplete_note=(
                "previously populated board returned zero listings after one retry"
                if empty_after_retry
                else None
            ),
        )
        result["coverage"] = coverage
        if coverage.get("status") == "partial" and result["status"] == "success":
            result["status"] = "partial"

        if (
            result["status"] == "success"
            and fingerprint is not None
            and state is not None
            and state.last_content_hash == fingerprint
        ):
            # The skip must still advance both freshness signals, otherwise an
            # unchanged board looks indistinguishable from a vanished one and
            # the expiry sweep below would retire live listings.
            seen = select(models.RawListing.opportunity_id).where(
                models.RawListing.source_id == source_id,
                models.RawListing.external_id.in_(board_external_ids),
            )
            recovered_slugs = set() if changed_slugs is not None else None
            _note_freshness_recoveries(session, seen, recovered_slugs)
            session.execute(
                update(models.Opportunity)
                .where(
                    models.Opportunity.company_id == company.id,
                    # Only listings actually returned by this board were seen.
                    # Touching the whole company would keep migrated-board and
                    # aggregator rows fresh forever on unchanged crawls.
                    models.Opportunity.id.in_(
                        select(models.RawListing.opportunity_id).where(
                            models.RawListing.source_id == source_id,
                            models.RawListing.external_id.in_(board_external_ids),
                        )
                    ),
                )
                .values(last_seen_at=func.now())
            )
            state.last_crawled_at = datetime.now(timezone.utc)
            _reopen_seen_inventory_listings(session, seen)
            session.commit()
            if recovered_slugs:
                run_changed_slugs.update(recovered_slugs)
            watchdog.beat(f"{activity}:unchanged-committed")
            try:
                _record_crawl_run(
                    session,
                    source_id=source_id,
                    tier=tier,
                    started_at=started_at,
                    run=crawl_run,
                    status=result["status"],
                    listings_found=result["listings_found"],
                    new_opps=result["new_opps"],
                    errors=result["errors"],
                    log=_log_with_coverage(
                        {
                            "company_slug": company_slug,
                            "board_token": board_token,
                            "skipped_unchanged": True,
                            **outcome,
                        },
                        result["coverage"],
                    ),
                )
                session.commit()
            except Exception as exc:
                try:
                    session.rollback()
                except Exception:
                    pass
                _emit(
                    f"WARNING: failed to record crawl_runs for {company_slug}: {exc}",
                )
            return result  # change-detection skip: nothing changed since last crawl

        # One bulk read of this board's existing raw_listings + this
        # company's opportunities/provenance (Doc handoffs/
        # PHASE-2-HANDOFF.md sec 2/5, "Lever 1") - replaces what used to be
        # ~4 of the ~5 per-listing round trips inside ingest_one() with
        # in-memory dict lookups. Reloaded after any rollback below, since
        # a rollback can leave it referencing pending objects (new
        # opportunities/raw_listings from earlier in the same uncommitted
        # batch) that just became invalid/detached.
        board_raw_by_external_id = load_source_raw_listings(
            session,
            source_id,
            external_ids=board_external_ids,
        )
        board_state = load_board_state(
            session,
            source_id,
            company.id,
            board_raw_by_external_id,
        )
        legacy_external_id = getattr(adapter, "legacy_external_id", None)
        if legacy_external_id is not None:
            legacy_by_new_id = {
                raw.external_id: legacy_id
                for raw in raw_listings
                if raw.external_id not in board_raw_by_external_id
                and (legacy_id := legacy_external_id(raw)) is not None
                and legacy_id != raw.external_id
            }
            claimed = claim_legacy_raw_listings(session, source_id, board_state, legacy_by_new_id)
            if claimed:
                # Keep renames through any later listing-batch rollback.
                session.commit()
                _emit(f"    {activity} claimed {claimed} legacy external ids")

        # Commit every BATCH_SIZE listings, not once per company (the
        # original bug) and not once per listing (the first fix). Per-
        # listing commits are correct but were measured live to be far too
        # slow on this network path: one 484-listing company alone consumed
        # most of a 25-minute job, because each commit is a full-durability
        # round-trip and round-trip count - not server processing time - is
        # what's actually slow here. last_seen_at touches are collected and
        # flushed in one bulk UPDATE per company, so per-25 commits mostly
        # flush genuinely changed rows. A failed listing now rolls back only
        # its own batch (still-uncommitted listings earlier in the SAME
        # batch are lost too, not just the failed one), not the whole
        # company - an acceptable, self-healing tradeoff: ingest is
        # idempotent, so anything lost just gets reprocessed on the next
        # 2-hour scheduled crawl, never duplicated or silently dropped.
        BATCH_SIZE = 25
        since_last_commit = 0
        # new_opps is counted as "pending" until its batch actually commits,
        # not the moment ingest_normalized_listing returns - otherwise a
        # later failure in the SAME uncommitted batch rolls back an earlier
        # listing's DB row while result["new_opps"] had already counted it,
        # silently overcounting.
        pending_new_opps = 0
        seen_opportunity_ids: set[int] = set()
        pending_changed_slugs: set[str] = set()

        def rollback_batch(exc: Exception, external_id: str) -> None:
            nonlocal board_raw_by_external_id, board_state
            nonlocal since_last_commit, pending_new_opps
            try:
                session.rollback()
            except Exception:
                pass
            # See the board_state comment above - a rollback can leave
            # it holding invalid/detached objects from this same
            # uncommitted batch. Reload fresh rather than risk a later
            # listing touching one; if the connection itself is what
            # broke, this raises too and is caught the same way,
            # exactly like every other per-listing failure here.
            try:
                board_raw_by_external_id = load_source_raw_listings(
                    session,
                    source_id,
                    external_ids=board_external_ids,
                )
                board_state = load_board_state(
                    session,
                    source_id,
                    company.id,
                    board_raw_by_external_id,
                )
            except Exception:
                pass
            since_last_commit = 0
            pending_new_opps = 0
            pending_changed_slugs.clear()
            result["errors"] += 1
            _emit(
                f"    {activity} listing error ({external_id}): {type(exc).__name__}: {exc}",
            )

        last_pending_external_id = ""
        for raw in raw_listings:
            if _is_stop_requested(should_stop):
                stopped_early = True
                result["status"] = "partial"
                break
            try:
                normalized = adapter.parse(raw)
                _opportunity, is_new = ingest_one(
                    session,
                    board_state,
                    source_id,
                    company.id,
                    raw,
                    normalized,
                    seen_opportunity_ids=seen_opportunity_ids,
                    changed_slugs=pending_changed_slugs,
                )
                last_pending_external_id = raw.external_id
                since_last_commit += 1
                if is_new:
                    pending_new_opps += 1
                if since_last_commit >= BATCH_SIZE:
                    session.commit()
                    watchdog.beat(f"{activity}:batch-committed")
                    run_changed_slugs.update(pending_changed_slugs)
                    committed_changed_slugs.update(pending_changed_slugs)
                    pending_changed_slugs.clear()
                    result["changed_slugs"] = len(committed_changed_slugs)
                    result["new_opps"] += pending_new_opps
                    since_last_commit = 0
                    pending_new_opps = 0
            except Exception as exc:
                rollback_batch(exc, raw.external_id)

        if since_last_commit > 0:
            try:
                session.commit()
                watchdog.beat(f"{activity}:batch-committed")
                run_changed_slugs.update(pending_changed_slugs)
                committed_changed_slugs.update(pending_changed_slugs)
                pending_changed_slugs.clear()
                result["changed_slugs"] = len(committed_changed_slugs)
                result["new_opps"] += pending_new_opps
            except Exception as exc:
                rollback_batch(exc, last_pending_external_id)

        # Seen timestamps can include linked opportunities outside this company.
        # Keep those writes in the same rollback/reload boundary as listing batches.
        try:
            recovered_slugs = set() if changed_slugs is not None else None
            if seen_opportunity_ids:
                ids = list(seen_opportunity_ids)
                for i in range(0, len(ids), 5000):
                    _note_freshness_recoveries(session, ids[i : i + 5000], recovered_slugs)
                    session.execute(
                        update(models.Opportunity)
                        .where(models.Opportunity.id.in_(ids[i : i + 5000]))
                        .values(last_seen_at=func.now())
                    )
                    _reopen_seen_inventory_listings(session, ids[i : i + 5000])

            if _is_stop_requested(should_stop):
                stopped_early = True
                result["status"] = "partial"

            if result["errors"] > 0 and result["status"] == "success":
                result["status"] = "partial"

            if fingerprint is not None and result["status"] == "success":
                if state is None:
                    state = models.SourceState(source_id=source_id, page_key=board_token)
                    session.add(state)
                state.last_content_hash = fingerprint
                state.last_crawled_at = datetime.now(timezone.utc)

            session.commit()
            if recovered_slugs:
                run_changed_slugs.update(recovered_slugs)
            watchdog.beat(f"{activity}:finished")
        except Exception as exc:
            # Not a listing: the seen-stamp / fingerprint write itself failed.
            rollback_batch(exc, "board finalize")
            if result["status"] == "success":
                result["status"] = "partial"

    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        result["status"] = "failed"
        result["errors"] += 1
        outcome = {**outcome, "board_state": "error"}
        # A bare `except Exception:` here used to discard the exception
        # entirely, so a source could report "failed, 1 error" with no cause
        # anywhere - not in the workflow log, not in crawl_runs. Crawl
        # 32183933552 hit this on himalayas, mongodb and vercel at once, all
        # with COMPLETE coverage, and there was nothing to debug from. The
        # per-listing handler already prints its cause; the handler that
        # fails a WHOLE source must not be quieter than the one that skips a
        # single row.
        result["failure_reason"] = f"{type(exc).__name__}: {exc}"
        _emit(
            f"    {activity} FAILED: {type(exc).__name__}: {exc}",
        )
        _emit(traceback.format_exc().rstrip("\n"), stream=sys.stderr)

    try:
        _record_crawl_run(
            session,
            source_id=source_id,
            tier=tier,
            started_at=started_at,
            run=crawl_run,
            status=result["status"],
            listings_found=result["listings_found"],
            new_opps=result["new_opps"],
            errors=result["errors"],
            log=_log_with_coverage(
                {"company_slug": company_slug, "board_token": board_token, **outcome},
                result["coverage"],
                result.get("failure_reason"),
            ),
        )
        session.commit()
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        _emit(f"WARNING: failed to record crawl_runs for {company_slug}: {exc}")

    return result


def _note_freshness_recoveries(
    session: Session,
    seen_ids: list[int] | Select,
    changed_slugs: set[str] | None,
) -> None:
    """Invalidate only recovered pages; never write or lock a whole board."""
    if changed_slugs is None:
        return
    changed_slugs.update(
        session.scalars(
            select(models.Opportunity.slug).where(
                models.Opportunity.id.in_(seen_ids),
                models.Opportunity.status == "active",
                without_safety_flag(),
                without_manual_override(),
                models.Opportunity.closed_at.is_not(None)
                | (~age_stale_expression() & verification_stale_expression()),
            )
        ).all()
    )


def _reopen_seen_rolling_listings(session: Session, seen_ids: list[int] | Select) -> None:
    """Feed presence reverses only an explicit rolling-window TTL closure."""
    session.execute(
        update(models.Opportunity)
        .where(
            models.Opportunity.id.in_(seen_ids),
            models.Opportunity.closed_at.is_not(None),
            models.Opportunity.meta["closed_reason"].astext == "rolling_window_ttl",
            (models.Opportunity.deadline.is_(None)) | (models.Opportunity.deadline > func.now()),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
        )
        .values(closed_at=None, meta=meta_without_closed_reason())
    )


def _reopen_seen_inventory_listings(session: Session, seen_ids: list[int] | Select) -> None:
    """Full-inventory presence cannot override a founder's safety withdrawal."""
    session.execute(
        update(models.Opportunity)
        .where(
            models.Opportunity.id.in_(seen_ids),
            models.Opportunity.status == "active",
            without_safety_flag(),
            without_manual_override(),
            models.Opportunity.closed_at.is_not(None),
            (models.Opportunity.deadline.is_(None)) | (models.Opportunity.deadline > func.now()),
        )
        .values(closed_at=None, meta=meta_without_closed_reason())
    )


def crawl_aggregator(
    session: Session,
    source: models.Source,
    adapter_class: type,
    max_seconds: float | None = None,
    should_stop: Callable[[], bool] | None = None,
    deadline_monotonic: float | None = None,
    changed_slugs: set[str] | None = None,
) -> dict:
    """Crawl a multi-company aggregator source (Doc 04 sec 1: best-effort
    tier; Doc handoffs/PHASE-2-HANDOFF.md sec 2/5, Part 2.5). Structurally
    parallel to crawl_company_board (same fingerprint skip, batch-commit,
    per-listing error isolation, and board_state bulk-read strategy), but
    one fetch spans many different companies, each resolved (matched or
    created, pipeline/company_resolution.py) per listing rather than fixed
    for the whole batch - so board_state is cached per resolved company_id
    instead of loaded once. The two functions are kept separate rather
    than merged into one parameterized version: forcing the fixed-company
    and resolved-per-listing cases through a single control flow would
    obscure the one real difference between them for no benefit given how
    carefully the round-trip/rollback behavior in both was already tuned.

    legal_status is not re-checked here - callers (run_tier) only ever
    pass sources already filtered to legal_status == "ok"; that filter is
    the actual kill switch and lives in exactly one place, not duplicated.
    """
    crawl_started_monotonic = time.monotonic()
    source_label = getattr(
        source,
        "adapter_key",
        getattr(adapter_class, "source_slug", adapter_class.__name__),
    )
    activity = str(source_label)
    source_id = source.id
    tier = source.crawl_tier
    started_at = datetime.now(timezone.utc)
    result = {
        "listings_found": 0,
        "new_opps": 0,
        "errors": 0,
        "status": "success",
        "changed_slugs": 0,
        "programme_company_changed": False,
        "stopped_early": False,
        "coverage": _coverage_record(
            fetched=0,
            mode="unknown",
            status="unknown",
            note="fetch did not complete",
        ),
    }
    run_changed_slugs = changed_slugs if changed_slugs is not None else set()
    committed_changed_slugs: set[str] = set()
    stopped_early = False
    budget_seconds = (
        max_seconds
        if max_seconds is not None
        else max((deadline_monotonic or crawl_started_monotonic) - crawl_started_monotonic, 0.0)
    )
    if deadline_monotonic is None and max_seconds is not None:
        deadline_monotonic = crawl_started_monotonic + max_seconds

    crawl_run = None

    def stop_now() -> bool:
        return _is_stop_requested(should_stop, deadline_monotonic)

    try:
        crawl_run = _begin_freshness_run(session, source_id, tier, started_at, {"aggregator": True})
        adapter = adapter_class()
        # Nothing may hold a database transaction open across the fetch.
        # The caller opens a Session and reads `Source` before getting here,
        # which starts a read-only transaction; the fetch that follows is pure
        # network I/O and can run for many minutes (himalayas paces 250 pages
        # 3s apart, ~750s), so that transaction sits IDLE far past the 120s
        # idle_in_transaction_session_timeout set in core/db.py. Postgres then
        # terminates the connection, and the first query AFTER the fetch dies:
        #
        #   InternalError: (psycopg.errors.IdleInTransactionSessionTimeout)
        #   terminating connection due to idle-in-transaction timeout
        #   [SQL: SELECT source_state ... page_key = 'aggregator']
        #
        # Crawl 32193971487 lost all 71 student-relevant himalayas listings
        # that way - fetched cleanly, coverage complete, ingested zero, and
        # last_success stayed `never`. Committing here ends the read-only
        # transaction so the fetch holds no connection state; the next query
        # opens a fresh transaction with its timeouts freshly applied. The
        # caller's Session uses expire_on_commit=False, so `source` stays
        # usable afterwards.
        session.commit()
        watchdog.beat(f"{activity}:fetch-start")
        stopped_early = stop_now()
        if stopped_early:
            raw_listings: list[RawListing] = []
        elif isinstance(adapter, UnstopAdapter):
            raw_listings = adapter.fetch(
                deadline_monotonic=deadline_monotonic,
                should_stop=stop_now,
            )
        else:
            raw_listings = list(adapter.fetch())
        watchdog.beat(f"{activity}:fetched")

        stopped_early = (
            stopped_early or bool(getattr(adapter, "stopped_early", False)) or stop_now()
        )
        result["listings_found"] = len(raw_listings)

        health = adapter.health()
        if health in {"broken", "degraded"}:
            result["status"] = "partial"
        if stopped_early:
            result["status"] = "partial"
        result["coverage"] = _coverage_from_adapter(
            adapter,
            str(source_label),
            result["listings_found"],
            health=health,
            stopped_early=stopped_early,
            board_name=str(source_label),
        )

        fingerprint = _board_fingerprint(raw_listings) if raw_listings else None
        state = None
        if not stopped_early:
            state = session.scalar(
                select(models.SourceState).where(
                    models.SourceState.source_id == source_id,
                    models.SourceState.page_key == "aggregator",
                )
            )

        if (
            result["status"] == "success"
            and fingerprint is not None
            and state is not None
            and state.last_content_hash == fingerprint
        ):
            recovered_slugs = set() if changed_slugs is not None else None
            if raw_listings:
                # Match the ATS unchanged path, refreshing returned raw IDs only.
                external_ids = [raw.external_id for raw in raw_listings]
                for start in range(0, len(external_ids), 5000):
                    seen = select(models.RawListing.opportunity_id).where(
                        models.RawListing.source_id == source_id,
                        models.RawListing.external_id.in_(external_ids[start : start + 5000]),
                    )
                    _note_freshness_recoveries(session, seen, recovered_slugs)
                    session.execute(
                        update(models.Opportunity)
                        .where(models.Opportunity.id.in_(seen))
                        .values(last_seen_at=func.now())
                    )
                    if source_label in ROLLING_WINDOW_SOURCES:
                        _reopen_seen_rolling_listings(session, seen)
                    if source_label in FULL_INVENTORY_SOURCES:
                        _reopen_seen_inventory_listings(session, seen)
            state.last_crawled_at = datetime.now(timezone.utc)
            session.commit()
            if recovered_slugs:
                run_changed_slugs.update(recovered_slugs)
            watchdog.beat(f"{activity}:unchanged-committed")
            try:
                _record_crawl_run(
                    session,
                    source_id=source_id,
                    tier=tier,
                    started_at=started_at,
                    run=crawl_run,
                    status=result["status"],
                    listings_found=result["listings_found"],
                    new_opps=result["new_opps"],
                    errors=result["errors"],
                    log=_log_with_coverage(
                        {"aggregator": True, "skipped_unchanged": True},
                        result["coverage"],
                    ),
                )
                session.commit()
            except Exception as exc:
                try:
                    session.rollback()
                except Exception:
                    pass
                _emit(f"WARNING: failed to record crawl_runs for aggregator: {exc}")
            return result  # change-detection skip: nothing changed since last crawl

        shared_raw_by_external_id: dict[str, models.RawListing] | None = None
        board_states: dict[int, object] = {}
        # Collect ids and stamp last_seen_at in bulk after the loop, exactly as
        # crawl_company_board already does. Without this, ingest_one falls back
        # to `opportunity.last_seen_at = func.now()` per listing, which is one
        # UPDATE round trip to Mumbai per row: pg_stat_statements recorded
        # 147,937 single-row `UPDATE opportunities SET last_seen_at=now()
        # WHERE id = $1` calls over 60 days - about one per aggregator listing
        # per crawl. The ATS path was given this treatment ("Lever 1") and the
        # aggregator path was missed.
        seen_opportunity_ids: set[int] = set()
        BATCH_SIZE = 25
        since_last_commit = 0
        pending_new_opps = 0
        pending_changed_slugs: set[str] = set()
        pending_programme_company_change = False

        for raw in raw_listings:
            if stop_now():
                stopped_early = True
                result["status"] = "partial"
                break
            try:
                normalized = adapter.parse(raw)
                company = resolve_company(
                    session,
                    normalized.company_name,
                    normalized.company_domain,
                    logo_hint_url=normalized.company_logo_url,
                )
                company_state = inspect(company, raiseerr=False)
                if company_state is not None and company_state.attrs.domain.history.has_changes():
                    pending_changed_slugs.update(
                        session.scalars(
                            select(models.Opportunity.slug).where(
                                models.Opportunity.company_id == company.id
                            )
                        )
                    )
                    if not pending_programme_company_change:
                        pending_programme_company_change = (
                            session.scalar(
                                select(models.Programme.id)
                                .where(models.Programme.company_id == company.id)
                                .limit(1)
                            )
                            is not None
                        )
                if shared_raw_by_external_id is None:
                    shared_raw_by_external_id = load_source_raw_listings(session, source_id)
                if company.id not in board_states:
                    board_states[company.id] = load_board_state(
                        session,
                        source_id,
                        company.id,
                        shared_raw_by_external_id,
                    )
                board_state = board_states[company.id]

                if source_label in GOVERNMENT_NOTICE_SOURCES:
                    previous_raw = board_state.raw_by_external_id.get(raw.external_id)
                    previous = (
                        board_state.opportunities_by_id.get(previous_raw.opportunity_id)
                        if previous_raw is not None
                        else None
                    )
                    if previous is not None and reopen_government_extension(
                        previous, str(source_label), normalized.deadline
                    ):
                        pending_changed_slugs.add(previous.slug)

                _opportunity, is_new = ingest_one(
                    session,
                    board_state,
                    source_id,
                    company.id,
                    raw,
                    normalized,
                    seen_opportunity_ids=seen_opportunity_ids,
                    changed_slugs=pending_changed_slugs,
                )
                since_last_commit += 1
                if is_new:
                    pending_new_opps += 1
                if since_last_commit >= BATCH_SIZE:
                    session.commit()
                    watchdog.beat(f"{activity}:batch-committed")
                    run_changed_slugs.update(pending_changed_slugs)
                    committed_changed_slugs.update(pending_changed_slugs)
                    pending_changed_slugs.clear()
                    if pending_programme_company_change:
                        result["programme_company_changed"] = True
                    pending_programme_company_change = False
                    result["changed_slugs"] = len(committed_changed_slugs)
                    result["new_opps"] += pending_new_opps
                    since_last_commit = 0
                    pending_new_opps = 0
            except Exception as exc:
                try:
                    session.rollback()
                except Exception:
                    pass
                # Same reasoning as crawl_company_board: a rollback can
                # leave board_states referencing objects (including newly
                # resolved companies) that were pending in this same
                # uncommitted batch and are now invalid/detached. Clear
                # the whole cache rather than risk a later listing
                # touching one.
                board_states = {}
                shared_raw_by_external_id = None
                since_last_commit = 0
                pending_new_opps = 0
                pending_changed_slugs.clear()
                pending_programme_company_change = False
                result["errors"] += 1
                _emit(
                    f"    listing error ({raw.external_id}): {type(exc).__name__}: {exc}",
                )

        if since_last_commit > 0:
            session.commit()
            watchdog.beat(f"{activity}:batch-committed")
            run_changed_slugs.update(pending_changed_slugs)
            committed_changed_slugs.update(pending_changed_slugs)
            pending_changed_slugs.clear()
            if pending_programme_company_change:
                result["programme_company_changed"] = True
            result["changed_slugs"] = len(committed_changed_slugs)
            result["new_opps"] += pending_new_opps

        # Bulk last_seen_at stamp, mirroring crawl_company_board. Ids from a
        # rolled-back batch are harmless here: the row simply does not exist,
        # so the UPDATE matches nothing - which is why the ATS path does not
        # clear this set on rollback either.
        if seen_opportunity_ids:
            recovered_slugs = set() if changed_slugs is not None else None
            seen_ids = list(seen_opportunity_ids)
            for start in range(0, len(seen_ids), 5000):
                _note_freshness_recoveries(session, seen_ids[start : start + 5000], recovered_slugs)
                session.execute(
                    update(models.Opportunity)
                    .where(models.Opportunity.id.in_(seen_ids[start : start + 5000]))
                    .values(last_seen_at=func.now())
                )
            if source_label in FULL_INVENTORY_SOURCES:
                # A source listing a listing as open is direct evidence it is open
                # under the absence ruling; a past deadline still proves closure.
                for start in range(0, len(seen_ids), 5000):
                    _reopen_seen_inventory_listings(session, seen_ids[start : start + 5000])
            if source_label in ROLLING_WINDOW_SOURCES:
                for start in range(0, len(seen_ids), 5000):
                    _reopen_seen_rolling_listings(session, seen_ids[start : start + 5000])
            session.commit()
            if recovered_slugs:
                run_changed_slugs.update(recovered_slugs)

        if stop_now():
            stopped_early = True
            result["status"] = "partial"
        result["stopped_early"] = stopped_early
        if result["errors"] > 0 and result["status"] == "success":
            result["status"] = "partial"
        if stopped_early:
            truncation_elapsed_seconds = time.monotonic() - crawl_started_monotonic
            result["truncation_elapsed_seconds"] = truncation_elapsed_seconds
            result["truncation_budget_seconds"] = budget_seconds
            _print_truncation(
                _TruncationEvent(
                    source=str(source_label),
                    elapsed_seconds=truncation_elapsed_seconds,
                    budget_seconds=budget_seconds,
                )
            )

        # An incomplete page set must never become the change-detection
        # fingerprint. Otherwise a later run with the same truncated prefix
        # could skip ingestion forever and leave the remaining pages unseen.
        if fingerprint is not None and result["status"] == "success":
            if state is None:
                state = models.SourceState(source_id=source_id, page_key="aggregator")
                session.add(state)
            state.last_content_hash = fingerprint
            state.last_crawled_at = datetime.now(timezone.utc)

        session.commit()
        watchdog.beat(f"{activity}:finished")

    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        result["status"] = "failed"
        result["errors"] += 1
        # A bare `except Exception:` here used to discard the exception
        # entirely, so a source could report "failed, 1 error" with no cause
        # anywhere - not in the workflow log, not in crawl_runs. Crawl
        # 32183933552 hit this on himalayas, mongodb and vercel at once, all
        # with COMPLETE coverage, and there was nothing to debug from. The
        # per-listing handler already prints its cause; the handler that
        # fails a WHOLE source must not be quieter than the one that skips a
        # single row.
        result["failure_reason"] = f"{type(exc).__name__}: {exc}"
        _emit(
            f"    {activity} FAILED: {type(exc).__name__}: {exc}",
        )
        _emit(traceback.format_exc().rstrip("\n"), stream=sys.stderr)

    if source_label == "github_lists" and result["status"] != "success":
        # Retirement reads coverage, so ingestion failures must also fail closed.
        result["coverage"] = result["coverage"] | {"status": "partial"}

    try:
        _record_crawl_run(
            session,
            source_id=source_id,
            tier=tier,
            started_at=started_at,
            run=crawl_run,
            status=result["status"],
            listings_found=result["listings_found"],
            new_opps=result["new_opps"],
            errors=result["errors"],
            log=_log_with_coverage(
                {"aggregator": True},
                result["coverage"],
                result.get("failure_reason"),
            ),
        )
        session.commit()
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        _emit(f"WARNING: failed to record crawl_runs for aggregator: {exc}")

    return result


def _refresh_prestige_matches(engine) -> dict[str, object] | None:
    try:
        with Session(engine) as session:
            result = match_prestige(session)
    except Exception as exc:
        _emit(
            "WARNING: prestige match after crawl failed: " f"{type(exc).__name__}: {exc}",
        )
        return None

    _emit(
        "prestige match after crawl: "
        f"scanned {result['scanned']}, ranked {result['ranked']}, "
        f"unranked {result['unranked']}",
    )
    return result


def _begin_ats_freshness_batch(engine, tier: int, ats_jobs: list[_AtsJob]) -> dict[int, int]:
    batch_run_ids = {}
    if ats_jobs:
        with Session(engine) as guard_session:
            for source_id in sorted({job.source_id for job in ats_jobs}):
                marker = models.CrawlRun(
                    source_id=source_id,
                    tier=tier,
                    started_at=datetime.now(timezone.utc),
                    status="running",
                    log={"freshness_batch": True},
                )
                guard_session.add(marker)
                guard_session.flush()
                batch_run_ids[source_id] = marker.id
            guard_session.commit()

    return batch_run_ids


def _finish_ats_freshness_batch(
    engine,
    batch_run_ids: dict[int, int],
    ats_jobs: list[_AtsJob],
    ats_coverage: dict[int, dict[str, Any]],
) -> None:
    if batch_run_ids:
        with Session(engine) as guard_session:
            for source_id, marker_id in batch_run_ids.items():
                positions = [p for p, job in enumerate(ats_jobs) if job.source_id == source_id]
                complete = all(
                    ats_coverage.get(p, {}).get("status") == "complete" for p in positions
                )
                guard_session.execute(
                    update(models.CrawlRun)
                    .where(models.CrawlRun.id == marker_id)
                    .values(
                        status="success" if complete else "partial",
                        finished_at=datetime.now(timezone.utc),
                    )
                )
            guard_session.commit()


def run_tier(
    tier: int,
    group: str = "all",
    *,
    aggregator_max_seconds: float | None = None,
    aggregator_group_max_seconds: float | None = None,
    ats_max_seconds: float | None = None,
    ats_ingest_workers: int | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    if aggregator_max_seconds is None:
        aggregator_max_seconds = _configured_aggregator_max_seconds()
    if aggregator_group_max_seconds is None:
        aggregator_group_max_seconds = _configured_aggregator_group_max_seconds()
    if ats_max_seconds is None:
        ats_max_seconds = _configured_ats_max_seconds()
    workers = (
        _configured_ats_ingest_workers()
        if ats_ingest_workers is None
        else max(1, min(ats_ingest_workers, MAX_ATS_INGEST_WORKERS))
    )
    if should_stop is None:
        should_stop = _STOP_REQUESTED.is_set

    changed_slugs: set[str] = set()
    programme_company_changed = False
    truncations: list[_TruncationEvent] = []
    coverage_by_source: dict[str, list[dict[str, Any]]] = {}

    engine = make_engine()
    # Fail fast if the query-timeout guard is missing; a pooler mismatch must never silently hang.
    verify_connection_guards(engine)
    watchdog.beat(f"{group}:db-guards-verified")

    # Gather the (source_id, company_id) work list with one short-lived
    # session, then process each company with its OWN fresh session below -
    # not one session shared across all 12 companies. A connection that goes
    # bad partway through company N would otherwise carry its damaged state
    # into every company after it, not just N; a fresh session per company
    # means a bad connection costs at most one company; the next gets a
    # clean slate (Doc 04 sec 7 - per-source isolation, extended to cover
    # connection health, not just exceptions).
    with Session(engine) as session:
        # legal_status == "ok" is the kill switch (Doc handoffs/
        # PHASE-2-HANDOFF.md sec 5): flipping any source's legal_status
        # away from "ok" stops it being crawled immediately, no code
        # change or deploy needed - the actual point of a kill switch.
        sources = session.scalars(
            select(models.Source).where(
                models.Source.crawl_tier == tier,
                models.Source.enabled.is_(True),
                models.Source.legal_status == "ok",
            )
        ).all()

        ats_jobs: list[_AtsJob] = []
        aggregator_jobs: list[tuple[int, str]] = []
        for source in sources:
            if group in ("ats", "all") and source.adapter_key in ATS_ADAPTERS:
                companies = session.scalars(
                    select(models.Company).where(models.Company.ats_type == source.adapter_key)
                ).all()
                ats_jobs.extend(
                    _AtsJob(
                        company_id=company.id,
                        source_id=source.id,
                        company_slug=company.slug,
                        adapter_key=source.adapter_key,
                        board_token=company.ats_board_id,
                        company_name=company.name,
                    )
                    for company in companies
                )
            elif group in ("aggregator", "all") and source.adapter_key in AGGREGATOR_ADAPTERS:
                aggregator_jobs.append((source.id, source.adapter_key))
            # else: adapter_key not registered in either dict - skip

        # Crawl the STALEST boards first so the time-boxed ATS loop (below)
        # rotates coverage fairly: a run that runs out of budget leaves the
        # boards it did not reach as the most-stale, so the NEXT run does them
        # first. Without this the fixed order meant the back half of the boards
        # was never crawled at all. One set-based read (not per board): map
        # (source_id, page_key) -> last_crawled_at; never-crawled boards (no
        # SourceState row, last_crawled_at NULL) sort first via datetime.min.
        # Initialised OUTSIDE the `if` on purpose: an aggregator-only run
        # (--group aggregator, which the daily workflow's RemoteOK step uses)
        # produces zero ats_jobs, and binding this only inside the branch made
        # the _order_ats_jobs call below raise UnboundLocalError and kill that
        # whole step. Caught by CI on e75202d.
        last_crawled_by_board: dict[tuple[int, str], datetime] = {}
        boards_with_previous_listings: set[tuple[int, str]] = set()
        if ats_jobs:
            source_ids = {job.source_id for job in ats_jobs}
            for state in session.scalars(
                select(models.SourceState).where(models.SourceState.source_id.in_(source_ids))
            ).all():
                state_key = (state.source_id, state.page_key)
                if state.last_crawled_at is not None:
                    last_crawled_by_board[state_key] = state.last_crawled_at
                if _state_has_previous_listings(state):
                    boards_with_previous_listings.add(state_key)
            ats_jobs = [
                replace(
                    job,
                    previously_had_listings=(
                        job.source_id,
                        job.board_token,
                    )
                    in boards_with_previous_listings,
                )
                for job in ats_jobs
            ]
        # Among equal staleness timestamps, prefer the newest-seeded company
        # so an arbitrary tie cannot leave new boards unreached for days.
        ats_jobs = _order_ats_jobs(ats_jobs, last_crawled_by_board)

        # Read every SourceState row for these sources once, then retain each
        # source's latest crawl time without assuming a particular page_key.
        last_crawled_by_source: dict[int, datetime] = {}
        if aggregator_jobs:
            aggregator_source_ids = {source_id for source_id, _ in aggregator_jobs}
            for state in session.scalars(
                select(models.SourceState).where(
                    models.SourceState.source_id.in_(aggregator_source_ids)
                )
            ).all():
                if state.last_crawled_at is not None:
                    previous_crawl = last_crawled_by_source.get(state.source_id)
                    if previous_crawl is None or state.last_crawled_at > previous_crawl:
                        last_crawled_by_source[state.source_id] = state.last_crawled_at
        aggregator_jobs = _order_aggregator_jobs(aggregator_jobs, last_crawled_by_source)
        watchdog.beat(f"{group}:worklist-loaded")

    # Fetches are pure HTTP and may safely overlap. The gather session above
    # is already closed here. Ingest workers each open their own board session;
    # no Session or ORM object crosses threads. Conflicting boards serialize.
    # Soft wall-clock budget: stop the ATS loop cleanly before the workflow's
    # hard step cap, so committed boards persist and the aggregator + tail
    # steps still run (a completed, GREEN run) instead of a SIGKILL at the cap.
    # Stalest-first ordering above means the boards skipped here are done first
    # next run. Only armed when there is ATS work (aggregator-only runs skip it).
    #
    # Armed BEFORE the prefetch, not after: the prefetch fetches every board's
    # HTTP up front and took ~3.5min in run 29800767109, so arming it afterward
    # silently pushed the real deadline ~3.5min past where the budget said it
    # was - the run then started a fresh board at ~23min and was SIGKILL'd
    # mid-ingest at the ATS step hard cap. The budget has to cover the phase it
    # bounds.
    ats_started_monotonic = time.monotonic() if ats_jobs else 0.0
    ats_deadline_monotonic = ats_started_monotonic + ats_max_seconds if ats_jobs else 0.0

    batch_run_ids = _begin_ats_freshness_batch(engine, tier, ats_jobs)

    prefetched_boards = _prefetch_ats_boards(ats_jobs, should_stop=should_stop)

    groups = _ats_ingest_groups(ats_jobs, prefetched_boards)
    _emit(f"ATS INGEST: {len(ats_jobs)} boards, {len(set(groups))} groups, {workers} workers")
    ats_coverage: dict[int, dict[str, Any]] = {}
    ats_truncation: _TruncationEvent | None = None
    ats_stop_message: str | None = None

    def may_start_board() -> bool:
        nonlocal ats_truncation, ats_stop_message
        if _is_stop_requested(should_stop):
            ats_truncation = _TruncationEvent(
                source="ATS",
                elapsed_seconds=time.monotonic() - ats_started_monotonic,
                budget_seconds=ats_max_seconds,
            )
            ats_stop_message = "Stop requested; ending ATS ingestion after committed work"
            return False
        now_monotonic = time.monotonic()
        if now_monotonic >= ats_deadline_monotonic:
            ats_truncation = _TruncationEvent(
                source="ATS",
                elapsed_seconds=now_monotonic - ats_started_monotonic,
                budget_seconds=ats_max_seconds,
            )
            ats_stop_message = "ATS time budget reached; ending after committed work"
            return False
        return True

    def record_fetch_failure(position: int, job: _AtsJob) -> None:
        # _prefetch_ats_boards already logged the isolated fetch error.
        ats_coverage[position] = _coverage_from_adapter(
            object(),
            job.adapter_key,
            0,
            health="degraded",
            board_name=job.board_token,
            incomplete_note="board fetch failed before ingestion",
        )

    def merge_outcome(position: int, job: _AtsJob, outcome: _AtsBoardOutcome) -> None:
        result = outcome.result
        if result is not None:
            _emit(f"{job.company_slug}: {result}")
            watchdog.beat(f"{job.adapter_key}:{job.board_token}:source-finished")
        changed_slugs.update(outcome.changed_slugs)
        if result is not None and isinstance(result.get("coverage"), dict):
            ats_coverage[position] = result["coverage"]

    if workers == 1:
        # Preserve the original inline order and exactly one clock read per
        # board-start check (plus the ATS start), including fetch failures.
        for position, job in enumerate(ats_jobs):
            if not may_start_board():
                break
            prefetched = prefetched_boards.get(job.company_slug)
            if prefetched is None:
                record_fetch_failure(position, job)
                continue
            merge_outcome(position, job, _ingest_ats_board(engine, job, prefetched, should_stop))
    elif ats_jobs:
        executor = ThreadPoolExecutor(
            max_workers=min(workers, len(ats_jobs)), thread_name_prefix="ats-ingest"
        )
        pending = list(range(len(ats_jobs)))
        in_flight = {}
        busy_groups: set[int] = set()
        try:
            while pending or in_flight:
                while ats_truncation is None and pending and len(in_flight) < workers:
                    # The first eligible board is always the oldest pending
                    # member of its group; a busy group never blocks others.
                    position = next(
                        (index for index in pending if groups[index] not in busy_groups), None
                    )
                    if position is None:
                        break
                    if not may_start_board():
                        break
                    pending.remove(position)
                    job = ats_jobs[position]
                    prefetched = prefetched_boards.get(job.company_slug)
                    if prefetched is None:
                        record_fetch_failure(position, job)
                        continue
                    future = executor.submit(
                        _ingest_ats_board, engine, job, prefetched, should_stop
                    )
                    in_flight[future] = position
                    busy_groups.add(groups[position])

                if not in_flight:
                    break
                completed, _ = wait(in_flight, timeout=0.5, return_when=FIRST_COMPLETED)
                for future in sorted(completed, key=in_flight.__getitem__):
                    position = in_flight.pop(future)
                    merge_outcome(position, ats_jobs[position], future.result())
                    busy_groups.remove(groups[position])
        finally:
            # A budget/stop gates starts only; submitted boards always drain.
            executor.shutdown(wait=True)

    if ats_truncation is not None:
        truncations.append(ats_truncation)
        _print_truncation(ats_truncation)
        _emit(ats_stop_message)

    for position, coverage in sorted(ats_coverage.items()):
        coverage_by_source.setdefault(ats_jobs[position].adapter_key, []).append(coverage)

    _finish_ats_freshness_batch(engine, batch_run_ids, ats_jobs, ats_coverage)

    aggregator_started_monotonic = time.monotonic()
    aggregator_group_deadline_monotonic = (
        aggregator_started_monotonic + aggregator_group_max_seconds
    )

    for job_index, (source_id, adapter_key) in enumerate(aggregator_jobs):
        if _is_stop_requested(should_stop):
            event = _TruncationEvent(
                source="aggregator group",
                elapsed_seconds=time.monotonic() - aggregator_started_monotonic,
                budget_seconds=aggregator_group_max_seconds,
            )
            truncations.append(event)
            _print_truncation(event)
            _emit("Stop requested; ending aggregator crawl after committed work")
            break

        now_monotonic = time.monotonic()
        if now_monotonic >= aggregator_group_deadline_monotonic:
            event = _TruncationEvent(
                source="aggregator group",
                elapsed_seconds=now_monotonic - aggregator_started_monotonic,
                budget_seconds=aggregator_group_max_seconds,
            )
            truncations.append(event)
            _print_truncation(event)
            _emit("Aggregator time budget reached; ending after committed work")
            break

        # A per-source budget alone does NOT guarantee every source runs: with
        # a 7200s per-source budget under an 8700s group ceiling, one slow
        # source can consume 83% of the group and the sources behind it are
        # skipped by the `break` above - the exact starvation that left devpost
        # and remoteok 11 days stale while unstop ate the shared budget.
        #
        # So the current source may use everything still remaining EXCEPT the
        # measured per-source reserve held back for each source behind it. That
        # guarantees no source is skipped, without the waste of dividing the
        # group evenly or charging every waiter like the slowest one.
        #
        # Even division was measured and found wanting: with 3 aggregators and an
        # 8700s ceiling each got 2900s, so unstop truncated at 95.4% coverage
        # after 2904s while devpost finished in 130s and remoteok in 240s. The
        # slow source was starved to hand surplus to two that did not need it.
        # With the current seven-aggregator set, per-source reserves give
        # unstop about 6680s and still leave measured headroom for the waiters.
        sources_remaining = len(aggregator_jobs) - job_index
        group_time_remaining = aggregator_group_deadline_monotonic - now_monotonic
        waiting_reserve_seconds = _aggregator_waiting_reserve_seconds(
            aggregator_jobs[job_index + 1 :]
        )
        available_seconds = group_time_remaining - waiting_reserve_seconds
        # The floor is itself capped at an even split of what is left. Without
        # that cap, a group ceiling smaller than the source reserves would hand
        # out deadlines PAST the group deadline, and the `break` above would
        # skip the sources behind - reintroducing the starvation this exists to
        # prevent.
        floor_seconds = min(
            _aggregator_reserve_seconds(adapter_key),
            group_time_remaining / sources_remaining,
        )
        source_budget_seconds = min(aggregator_max_seconds, max(available_seconds, floor_seconds))
        source_deadline_monotonic = now_monotonic + source_budget_seconds
        with Session(engine, expire_on_commit=False) as session:
            source = session.get(models.Source, source_id)
            try:
                result = crawl_aggregator(
                    session,
                    source,
                    AGGREGATOR_ADAPTERS[adapter_key],
                    # The fair share, not the nominal per-source budget, so a
                    # truncation is reported against the budget actually applied.
                    max_seconds=source_budget_seconds,
                    should_stop=should_stop,
                    deadline_monotonic=source_deadline_monotonic,
                    changed_slugs=changed_slugs,
                )
            except Exception as exc:
                try:
                    session.rollback()
                except Exception:
                    pass
                _emit(f"ERROR: {adapter_key} aggregator crawl raised unexpectedly: {exc}")
                continue
            programme_company_changed |= bool(result.get("programme_company_changed"))
            _emit(f"{adapter_key} (aggregator): {result}")
            watchdog.beat(f"{adapter_key}:source-finished")
            coverage = result.get("coverage")
            if isinstance(coverage, dict):
                coverage_by_source.setdefault(adapter_key, []).append(coverage)
            if result.get("stopped_early"):
                truncations.append(
                    _TruncationEvent(
                        source=adapter_key,
                        elapsed_seconds=float(result.get("truncation_elapsed_seconds", 0.0)),
                        budget_seconds=float(result.get("truncation_budget_seconds", 0.0)),
                    )
                )

    _refresh_prestige_matches(engine)
    if programme_company_changed:
        notify_changed(changed_slugs, paths=PROGRAMME_PATHS)
    else:
        notify_changed(changed_slugs)
    watchdog.beat(f"{group}:revalidation-notified")
    _print_coverage_summary(coverage_by_source)
    _print_truncation_summary(truncations)


def _handle_stop_signal(_signum: int, _frame: object) -> None:
    """Let the active crawl reach its next safe commit/close boundary."""
    _STOP_REQUESTED.set()


def _install_stop_handlers() -> dict[int, object]:
    previous_handlers: dict[int, object] = {}
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        try:
            previous_handlers[signal_number] = signal.getsignal(signal_number)
            signal.signal(signal_number, _handle_stop_signal)
        except ValueError:
            # Signal handlers can only be changed on the main thread. CLI
            # execution is on that thread; this makes direct/test callers
            # harmless if they are not.
            pass
    return previous_handlers


def _restore_stop_handlers(previous_handlers: dict[int, object]) -> None:
    for signal_number, previous_handler in previous_handlers.items():
        signal.signal(signal_number, previous_handler)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", type=int, required=True)
    parser.add_argument("--group", choices=("ats", "aggregator", "all"), default="all")
    args = parser.parse_args()
    _STOP_REQUESTED.clear()
    previous_handlers = _install_stop_handlers()
    try:
        with watchdog.watch(on_soft_hang=_STOP_REQUESTED.set):
            watchdog.beat(f"tier-{args.tier}:{args.group}:start")
            run_tier(args.tier, args.group)
    finally:
        _restore_stop_handlers(previous_handlers)


if __name__ == "__main__":
    main()
