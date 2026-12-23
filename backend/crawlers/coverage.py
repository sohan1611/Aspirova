"""Crawl coverage: how much of a source one crawl actually saw.

Every crawl run stores a coverage record in ``crawl_runs.log["coverage"]``:

- ``fetched``: listings the crawl returned.
- ``expected_total``: the total the source declared, when it declares one.
- ``mode``: how completeness was judged. ``declared_total`` compares against
  the source's own total, ``full_list`` means the board returns its whole set
  in one response (Greenhouse, Lever and similar), and ``unknown`` means
  neither applies.
- ``status``: ``complete``, ``partial`` or ``unknown``.

The status matters beyond logging. Before ``pipeline/expire.py`` closes a
full-inventory aggregator listing for being absent, it requires the source's
latest crawl to have recorded complete coverage (or none), because a partial
crawl cannot prove that a listing is gone.

Adapters may describe their own coverage with a ``coverage()`` method. Otherwise
``FULL_LIST_SOURCE_KEYS`` marks the full-list boards, and everything else is
``unknown``.
"""

from typing import Any

FULL_LIST_SOURCE_KEYS = {
    "ashby",
    "greenhouse",
    "keka",
    "lever",
    "recruitee",
    "workable",
}


def _coerce_non_negative_int(value: object) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(parsed, 0)


def coverage_record(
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


def coverage_from_adapter(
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
    force_incomplete |= getattr(adapter, "last_board_state", None) == "error"
    coverage_method = getattr(adapter, "coverage", None)
    if callable(coverage_method):
        try:
            raw_coverage = coverage_method()
        except Exception as exc:
            return coverage_record(
                fetched=fetched,
                mode="unknown",
                status="partial" if force_incomplete else "unknown",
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
            return coverage_record(
                fetched=fetched,
                expected_total=expected_total,
                mode=mode,
                status=str(status),
                note=str(note) if note else None,
                details=details if isinstance(details, dict) else None,
            )

    if source_key in FULL_LIST_SOURCE_KEYS:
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
            return coverage_record(
                fetched=fetched,
                mode="full_list",
                status="complete",
                note="full-list board returned its complete set",
                details=details,
            )
        return coverage_record(
            fetched=fetched,
            mode="full_list",
            status="partial",
            note=incomplete_note or "full-list board did not complete cleanly",
            details=details,
        )

    return coverage_record(
        fetched=fetched,
        mode="unknown",
        status="partial" if force_incomplete else "unknown",
        note="source declares no total",
    )


def log_with_coverage(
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


def merge_coverage(records: list[dict[str, Any]]) -> dict[str, Any]:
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
        return coverage_record(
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
        return coverage_record(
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
        return coverage_record(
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
    return coverage_record(
        fetched=fetched,
        mode="unknown",
        status="unknown",
        note=note,
    )


def coverage_line(source_key: str, coverage: dict[str, Any]) -> str:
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
