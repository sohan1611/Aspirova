"""Fail-safe absence retirement, independent of contact/coverage reporting."""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import models
from core.timeutil import as_utc

BASELINE_RUNS = 7
MIN_BASELINE_FRACTION = 0.5
# Below this share of finished boards, a source-wide problem is the likelier
# explanation, so the whole source keeps its listings until the next crawl.
MIN_COMPLETE_BOARDS = 0.5
BOARD_INVENTORY_SOURCES = frozenset(
    {
        "greenhouse",
        "lever",
        "ashby",
        "smartrecruiters",
        "recruitee",
        "workable",
        "keka",
    }
)


def _complete_volume(run: dict) -> int | None:
    if run.get("status") != "success" or run.get("finished_at") is None or run.get("errors"):
        return None
    coverage = (run.get("log") or {}).get("coverage")
    if coverage is not None and coverage.get("status") != "complete":
        return None
    found = run.get("listings_found")
    return found if found is not None and found > 0 else None


def permits_absence(latest: dict, history: list[dict]) -> bool:
    """Only sustained, complete daily runs can reset an established baseline."""
    if _complete_volume(latest) is None:
        return False
    # The latest recorded attempt represents each prior UTC day. A failed
    # attempt or a gap breaks the streak, but neither weakens the baseline.
    by_day = {}
    for run in (latest, *history):
        timestamp = run.get("started_at") or run.get("finished_at")
        if timestamp is not None:
            by_day.setdefault(as_utc(timestamp).date(), run)

    trusted: deque[int] = deque(maxlen=BASELINE_RUNS)
    short_runs: list[int] = []
    previous_day = None
    for day, run in sorted(by_day.items()):
        if previous_day is None or day - previous_day != timedelta(days=1):
            short_runs.clear()
        previous_day = day
        found = _complete_volume(run)
        if found is None:
            short_runs.clear()
            continue
        if not trusted or found >= median(trusted) * MIN_BASELINE_FRACTION:
            if run is latest:
                return bool(trusted)
            trusted.append(found)
            short_runs.clear()
            continue
        short_runs.append(found)
        if len(short_runs) == BASELINE_RUNS:
            threshold = median(short_runs) * MIN_BASELINE_FRACTION
            trusted.clear()
            trusted.extend(count for count in short_runs if count >= threshold)
            short_runs.clear()
            if run is latest:
                return found >= threshold
    return False


def batch_blocks_source(batch: dict) -> bool:
    """Whether a crawl batch is too weak for any of its boards to prove absence.

    A batch that never finished blocks the source. One that finished with some
    unreadable boards does not: each board is judged on its own run, so a dead
    board holds only its own listings. Without recorded counts (runs from before
    they existed) a partial batch keeps blocking the source.
    """
    if batch["finished_at"] is None or batch["status"] not in {"success", "partial"}:
        return True
    if batch["status"] == "success":
        return False
    log = batch["log"] or {}
    boards, complete = log.get("boards"), log.get("boards_complete")
    return not boards or complete is None or complete < boards * MIN_COMPLETE_BOARDS


def blocked_absence_scopes(
    session: Session, *, inventory_sources: frozenset[str]
) -> tuple[set[int], list[tuple[int, str]]]:
    # Batch maintenance only: narrow crawl history, never opportunity row locks.
    rows = session.execute(
        select(
            models.CrawlRun.source_id,
            models.CrawlRun.status,
            models.CrawlRun.started_at,
            models.CrawlRun.finished_at,
            models.CrawlRun.errors,
            models.CrawlRun.listings_found,
            models.CrawlRun.log,
        )
        .join(models.Source, models.Source.id == models.CrawlRun.source_id)
        .where(models.Source.adapter_key.in_(inventory_sources | BOARD_INVENTORY_SOURCES))
        .where(models.CrawlRun.started_at >= datetime.now(timezone.utc) - timedelta(days=30))
        .order_by(models.CrawlRun.started_at.desc(), models.CrawlRun.id.desc())
    ).mappings()
    scopes = defaultdict(list)
    batches = {}
    for row in rows:
        log = row["log"] or {}
        if log.get("freshness_batch"):
            batches.setdefault(row["source_id"], row)
        else:
            scopes[(row["source_id"], log.get("board_token"))].append(dict(row))
    sources = {key for key, row in batches.items() if batch_blocks_source(row)}
    boards = []
    for (source_id, token), runs in scopes.items():
        if not permits_absence(runs[0], runs[1:]):
            if token is None:
                sources.add(source_id)
            else:
                boards.append((source_id, token))
    print(
        f"ABSENCE BREAKER: scopes={len(scopes)} blocked_sources={len(sources)} blocked_boards={len(boards)}",
        flush=True,
    )
    if sources or boards:
        print(
            f"::warning::Absence retirement held: source_scopes={len(sources)} board_scopes={len(boards)}",
            flush=True,
        )
    return sources, boards
