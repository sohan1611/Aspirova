"""Bounded destination checks, verification refresh and recent-closure rescue.

The scheduled worker uses source cadence, including dated and rolling feeds.
Legacy callers keep the undated-only queue. HTTP 404/410 and explicit
Greenhouse or Jobicy removal pages close rows.

This module does the HTTP side (per-host request limits, the Workday checker,
batching under a time budget) and runs the loop in ``check_listing_liveness``.
Choosing candidates and writing results back live in ``pipeline.liveness_db``.
"""

from collections import ChainMap, Counter, defaultdict, deque
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from heapq import heappop, heappush
from html import unescape
from threading import Lock, TIMEOUT_MAX
from time import monotonic, sleep
from typing import Any, Literal
from urllib.parse import unquote_to_bytes, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import models
from core.freshness import RESCUE_DELAY_SECONDS, SOURCE_CADENCE
from core.public_http import public_client
from crawlers.common import USER_AGENT, retry_after_seconds
from crawlers.workday import (
    PAGE_SIZE,
    WorkdayPacing,
    SEARCH_TERMS,
    cxs_endpoints,
    cxs_search_body,
    cxs_search_page,
    job_posting_info,
)
from pipeline.liveness_db import (
    LivenessCandidate,
    LivenessStatus,
    can_reopen,
    closure_rejection_reasons,
    mark_closed,
    remember_rate_limit,
    remember_workday_contact,
    reopen_verified,
    select_candidates,
    select_freshness_candidates,
    stamp_checked,
    store_observations,
)
from pipeline.destination_check import (
    CheckBudgetExceeded,
    ForbiddenHostSkipped,
    RateLimitDeferred,
    inspect_destination,
    observation_liveness,
    public_dns,
)
from core.destination_facts import registrable_domain, url_key

DEFAULT_LIMIT = 1500
DEFAULT_MAX_SECONDS = 600
DEFAULT_CONCURRENCY = 10
BATCH_SIZE = 50
HTTP_TIMEOUT_SECONDS = 10.0
WORKDAY_BACKOFF_SECONDS = 30.0
WORKDAY_RUN_REQUEST_CAP = 1200
FORBIDDEN_BURST = 3
WORKDAY_LIST_PAGE_CAP = 6
SHORT_RETRY_AFTER_SECONDS = 60.0
RATE_LIMIT_DEFERRED = "deferred_rate_limited"
TIME_KINDS = ("http", "sleep", "lock")

CheckStatus = Literal["alive", "closed", "inconclusive", "skipped"]
NOT_ATTEMPTED_CIRCUIT = "not_attempted_circuit"
NOT_ATTEMPTED_BUDGET = "not_attempted_budget"
SKIP_REASONS = (
    "list_unmatched",
    "list_absent",
    "list_partial",
    NOT_ATTEMPTED_CIRCUIT,
    NOT_ATTEMPTED_BUDGET,
)
INCONCLUSIVE_REASONS = (
    "timeout",
    "403",
    "429",
    "5xx",
    "other_4xx",
    "parse_or_shape",
    "redirect",
    "lock_or_budget",
    "other",
)


Check = tuple[LivenessCandidate, CheckStatus, dict | None]


@dataclass
class LivenessSourceCounts:
    requested: int = 0
    scanned: int = 0
    closed: int = 0
    not_applied: int = 0
    alive: int = 0
    inconclusive: int = 0
    reopened: int = 0
    skipped: int = 0
    not_attempted_circuit: int = 0
    not_attempted_budget: int = 0
    oldest_due_hours: float = 0.0
    reasons: Counter[str] = field(default_factory=Counter)
    not_applied_reasons: Counter[str] = field(default_factory=Counter)


@dataclass
class LivenessResult(LivenessSourceCounts):
    timed_out: bool = False
    gone: int = 0
    workday_list: Counter[str] = field(default_factory=Counter)
    workday_tenants: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    source_time: dict[str, dict[str, float]] = field(default_factory=dict)
    workday_cluster_time: dict[str, dict[str, float]] = field(default_factory=dict)
    total_time: dict[str, float] = field(default_factory=dict)
    elapsed_seconds: float = 0.0
    by_source: dict[str, LivenessSourceCounts] = field(
        default_factory=lambda: defaultdict(LivenessSourceCounts)
    )


def _inconclusive_reason(observation: dict | None) -> str:
    if observation is None:
        return "other"
    reason = observation.get("failure_reason")
    if reason in INCONCLUSIVE_REASONS:
        return reason
    code = observation.get("http_status")
    if code in {403, 429}:
        return str(code)
    if code is not None:
        if 500 <= code < 600:
            return "5xx"
        if 400 <= code < 500:
            return "other_4xx"
        if 300 <= code < 400:
            return "redirect"
    return "other"


class ForbiddenHosts:
    """Remember a run's consecutive 403s for ordinary destination hosts."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._lock = Lock()

    def blocked(self, host: str) -> bool:
        with self._lock:
            return self._counts[host.removeprefix("www.")] >= FORBIDDEN_BURST

    def record(self, host: str, status: int) -> None:
        host = host.removeprefix("www.")
        with self._lock:
            if self._counts[host] >= FORBIDDEN_BURST:
                return
            if status == 403:
                self._counts[host] += 1
            else:
                self._counts.pop(host, None)


def _skip(candidate: LivenessCandidate, reason: str) -> Check:
    return candidate, "skipped", {"failure_reason": reason}


def classify_liveness_status_code(status_code: int) -> LivenessStatus:
    if status_code in {404, 410}:
        return "closed"
    if 200 <= status_code < 400:
        return "alive"
    return "inconclusive"


def _workday_host(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return None
    return host if host.endswith(".myworkdayjobs.com") else None


def _workday_cluster(url: str) -> str | None:
    host = _workday_host(url)
    return host.rsplit(".", 3)[-3] if host else None


def _host_key(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return _workday_cluster(url) or (host.removeprefix("www.") if host else None)


def _source_name(candidate: LivenessCandidate) -> str:
    return candidate.source if candidate.source in SOURCE_CADENCE else "other"


class LivenessTime:
    """Merge concurrent intervals so totals describe wall-clock time."""

    def __init__(self) -> None:
        self.intervals: dict[tuple[str, str | None, str], list[tuple[float, float]]] = defaultdict(
            list
        )
        self._lock = Lock()

    @contextmanager
    def measure(self, source: str, cluster: str | None, kind: str) -> Iterator[None]:
        start = monotonic()
        try:
            yield
        finally:
            end = monotonic()
            with self._lock:
                self.intervals[source, cluster, kind].append((start, end))

    @staticmethod
    def _seconds(intervals: list[tuple[float, float]]) -> float:
        seconds = 0.0
        end = float("-inf")
        for start, stop in sorted(intervals):
            seconds += max(0.0, stop - max(start, end))
            end = max(end, stop)
        return seconds

    def totals(self, *, source: str | None = None, cluster: str | None = None) -> dict[str, float]:
        by_kind: dict[str, list[tuple[float, float]]] = {kind: [] for kind in TIME_KINDS}
        for (entry_source, entry_cluster, kind), intervals in self.intervals.items():
            if (source is None or source == entry_source) and (
                cluster is None or cluster == entry_cluster
            ):
                by_kind[kind].extend(intervals)
        return {
            **{kind: self._seconds(intervals) for kind, intervals in by_kind.items()},
            "active": self._seconds([entry for items in by_kind.values() for entry in items]),
        }


class RequestLimits:
    """Rate-limit state shared by every request in one liveness run."""

    def __init__(self, deadline: float, timing: LivenessTime) -> None:
        self.deadline = deadline
        self.timing = timing
        self.cooldown_until: dict[str, float] = {}
        self._consecutive: Counter[str] = Counter()
        self._open: set[str] = set()
        self._locks: dict[str, Any] = {}
        self._guard = Lock()
        self.requests: Counter[str] = Counter()

    def request_started(self, source: str) -> None:
        with self._guard:
            self.requests[source] += 1

    def deferred(self, key: str | None, *, at: float | None = None) -> bool:
        return key in self._open or (
            self._consecutive.get(key, 0) > 0
            and (monotonic() if at is None else at) < self.cooldown_until.get(key, 0)
        )

    def record(self, key: str, response: httpx.Response | None, *, workday: bool) -> bool:
        if response is None or response.status_code not in ({429, 503} if workday else {429}):
            self._consecutive.pop(key, None)
            return False
        self._consecutive[key] += 1
        after = retry_after_seconds(response)
        if after is not None and after < SHORT_RETRY_AFTER_SECONDS:
            delay = after
        elif self._consecutive[key] >= 2:
            self._open.add(key)
            self.cooldown_until.pop(key, None)
            return True
        else:
            delay = max(WORKDAY_BACKOFF_SECONDS, after or 0.0)
        self.cooldown_until[key] = monotonic() + delay
        return True

    @contextmanager
    def slot(self, key: str, source: str, cluster: str | None) -> Iterator[None]:
        with self._guard:
            lock = self._locks.setdefault(key, Lock())
        with self.acquire(lock, source, cluster):
            if self.deferred(key):
                raise RateLimitDeferred
            if monotonic() >= self.deadline:
                raise CheckBudgetExceeded
            yield

    @contextmanager
    def acquire(self, lock: Any, source: str, cluster: str | None) -> Iterator[None]:
        with self.timing.measure(source, cluster, "lock"):
            acquired = lock.acquire(timeout=min(TIMEOUT_MAX, max(0, self.deadline - monotonic())))
        if not acquired:
            raise CheckBudgetExceeded
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def stream(
        self, client: httpx.Client, url: str, source: str, forbidden: ForbiddenHosts | None
    ) -> Iterator[httpx.Response]:
        host = urlsplit(url).hostname or ""
        key = host.removeprefix("www.")
        with self.slot(key, source, None):
            # Recheck under the host lock for redirects arriving from other hosts.
            if forbidden is not None and forbidden.blocked(host):
                raise ForbiddenHostSkipped
            with self.timing.measure(source, None, "http"):
                received_status = False
                try:
                    self.request_started(source)
                    with client.stream("GET", url, follow_redirects=False) as response:
                        received_status = True
                        self.record(key, response, workday=False)
                        if forbidden is not None:
                            forbidden.record(host, response.status_code)
                        yield response
                except httpx.RequestError:
                    if not received_status:
                        self.record(key, None, workday=False)
                    raise


def _valid_workday_detail(response: httpx.Response) -> bool:
    try:
        return job_posting_info(response.json()) is not None
    except ValueError:
        return False


def _workday_posting_path(path: str) -> tuple[bytes, ...]:
    # Decode individual segments so an encoded slash cannot change path identity.
    return tuple(unquote_to_bytes(segment) for segment in path.removesuffix("/").split("/"))


def _workday_title_query(candidate: LivenessCandidate) -> str:
    return " ".join(unescape(candidate.title or "").split())


class WorkdayPageCapReached(Exception):
    """This tenant has used its list request allowance across all sites."""


class WorkdayLivenessChecker:
    """Check the posting API while retaining the crawler's tenant pacing."""

    def __init__(self, deadline: float = float("inf"), limits: RequestLimits | None = None) -> None:
        self.deadline = deadline
        self.limits = limits or RequestLimits(deadline, LivenessTime())
        self.pacing = WorkdayPacing()
        self.cooldown_until = self.pacing.centre_until
        self.forbidden = ForbiddenHosts()
        self._list_attempts: Counter[str] = Counter()
        self.requests: Counter[str] = Counter()
        self._request_count = 0
        self._page_lock = Lock()

    def blocked(self, url: str, *, at: float | None = None) -> bool:
        host = _workday_host(url)
        return bool(
            host
            and (
                self.forbidden.blocked(host)
                or self.pacing.blocked(
                    host, _workday_cluster(url) or host, monotonic() if at is None else at
                )
            )
        )

    def employer_retry_at(self, url: str, now: float) -> float | None:
        """Give the scheduler only cooldowns it can wait out for this employer."""
        host = _workday_host(url)
        if (
            not host
            or self.forbidden.blocked(host)
            or self._request_count >= WORKDAY_RUN_REQUEST_CAP
        ):
            return None
        centre = _workday_cluster(url) or host
        resumes = self.pacing.tenant_until.get(host, 0.0)
        if self.pacing.centre_until.get(centre, 0.0) <= now < resumes < self.deadline:
            return resumes
        return None

    def _request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        on_attempt: Callable[[], None] | None = None,
        source: str = "workday",
        **kwargs: Any,
    ) -> httpx.Response:
        host = urlsplit(url).hostname or ""
        cluster = _workday_cluster(url) or host
        with self.limits.slot(cluster, source, cluster):
            if self.blocked(url):
                raise RateLimitDeferred
            with self._page_lock:
                if self._request_count >= WORKDAY_RUN_REQUEST_CAP:
                    raise CheckBudgetExceeded
            with self.limits.timing.measure(source, cluster, "sleep"):
                if not self.pacing.pace(host, self.deadline, clock=monotonic, sleeper=sleep):
                    raise CheckBudgetExceeded
            if self.blocked(url):
                raise RateLimitDeferred
            with self._page_lock:
                if self._request_count >= WORKDAY_RUN_REQUEST_CAP:
                    raise CheckBudgetExceeded
                if on_attempt is not None:
                    on_attempt()
                self._request_count += 1
                self.requests[_workday_scope(url)] += 1
            remaining = min(HTTP_TIMEOUT_SECONDS, max(0.001, self.deadline - monotonic()))
            try:
                with self.limits.timing.measure(source, cluster, "http"):
                    self.limits.request_started(source)
                    response = client.request(
                        method,
                        url,
                        headers={"User-Agent": USER_AGENT},
                        follow_redirects=False,
                        timeout=remaining,
                        **kwargs,
                    )
            except httpx.RequestError:
                self.pacing.record(host, cluster, None, monotonic())
                raise
            self.forbidden.record(host, response.status_code)
            self.pacing.record(host, cluster, response, monotonic())
            return response

    def observe(
        self,
        url: str,
        client: httpx.Client,
        *,
        expected_title: str | None = None,
        source: str = "workday",
    ) -> dict:
        endpoints = cxs_endpoints(url)
        if endpoints is None:
            return {
                "url_key": url_key(url),
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "status": "unknown",
                "warnings": [],
                "failure_reason": "parse_or_shape",
            }
        # A Workday SPA can return 200 for a missing job; retain the CXS detail check.
        # TRUST-01 supersedes controlled-403 closure: an auth response is never absence.
        return inspect_destination(
            url,
            client,
            request_url=endpoints[1],
            request=lambda target: self._request(client, "GET", target, source=source),
            expected_title=expected_title,
            valid_response=_valid_workday_detail,
        )

    def check(self, url: str, client: httpx.Client) -> LivenessStatus:
        return observation_liveness(self.observe(url, client))

    def sweep(
        self, client: httpx.Client, endpoint: str, candidates: list[LivenessCandidate]
    ) -> tuple[list[Check], Counter[str]]:
        counts: Counter[str] = Counter()
        parts = urlsplit(endpoint)
        host = parts.hostname or ""
        if self.blocked(endpoint):
            return [_skip(candidate, NOT_ATTEMPTED_CIRCUIT) for candidate in candidates], counts
        if not public_dns(host, 443):
            counts["other"] += 1
            return [_skip(candidate, "list_unmatched") for candidate in candidates], counts

        board = endpoint.removesuffix("/jobs")
        by_detail: dict[tuple[bytes, ...], list[LivenessCandidate]] = defaultdict(list)
        for candidate in candidates:
            endpoints = cxs_endpoints(candidate.apply_url)
            if endpoints is not None and endpoints[0] == endpoint:
                by_detail[_workday_posting_path(endpoints[1].removeprefix(board))].append(candidate)
        titles = [_workday_title_query(candidate).casefold() for candidate in candidates]
        weights = {term: sum(term in title for title in titles) for term in SEARCH_TERMS}
        terms = sorted(
            (term for term in SEARCH_TERMS if weights[term]), key=weights.get, reverse=True
        )
        queue = deque((term, 0, 0) for term in (terms or [""]))
        matches: list[Check] = []
        domain = registrable_domain(host)
        unfinished = None

        def has_pages() -> bool:
            with self._page_lock:
                return self._list_attempts[host] < WORKDAY_LIST_PAGE_CAP

        def read_page(
            term: str, offset: int, *, exact_title: bool = False
        ) -> tuple[int, int, list[dict[str, Any]]] | None:
            nonlocal unfinished

            def count_request() -> None:
                if self._list_attempts[host] >= WORKDAY_LIST_PAGE_CAP:
                    raise WorkdayPageCapReached
                self._list_attempts[host] += 1
                counts["requests"] += 1
                if exact_title:
                    counts["exact_title_requests"] += 1

            if not has_pages():
                unfinished = NOT_ATTEMPTED_BUDGET
                return None
            try:
                response = self._request(
                    client,
                    "POST",
                    endpoint,
                    on_attempt=count_request,
                    json=cxs_search_body(term, offset),
                )
            except httpx.TimeoutException:
                unfinished = "list_partial"
                counts["timeout"] += 1
                return None
            except (WorkdayPageCapReached, CheckBudgetExceeded):
                unfinished = NOT_ATTEMPTED_BUDGET
                return None
            except RateLimitDeferred:
                unfinished = NOT_ATTEMPTED_CIRCUIT
                return None
            except httpx.RequestError:
                unfinished = "list_partial"
                counts["other"] += 1
                return None
            if response is None or not response.is_success:
                code = response.status_code if response is not None else None
                unfinished = (
                    NOT_ATTEMPTED_CIRCUIT
                    if code in {429, 503} and not counts["pages"]
                    else "list_partial"
                )
                reason = (
                    str(code) if code in {404, 410} else _inconclusive_reason({"http_status": code})
                )
                counts[reason] += 1
                return None
            try:
                page = cxs_search_page(response.json(), offset)
            except ValueError:
                page = None
            if page is None:
                unfinished = "list_partial"
                counts["parse_or_shape"] += 1
                return None
            counts["pages"] += 1
            return response.status_code, *page

        def record_matches(code: int, postings: list[dict[str, Any]]) -> int:
            before = len(matches)
            checked_at = datetime.now(timezone.utc).isoformat()
            for posting in postings:
                path = posting.get("externalPath")
                title = posting.get("title")
                if not isinstance(path, str) or not isinstance(title, str) or not title.strip():
                    continue
                # The exact tenant, site and external posting path are required.
                # Search text, title and requisition-like bullet fields alone
                # cannot prove the listing identified by a different path.
                for candidate in by_detail.pop(_workday_posting_path(path), ()):
                    matches.append(
                        (
                            candidate,
                            "alive",
                            {
                                "url_key": url_key(candidate.apply_url),
                                "status": "alive",
                                "http_status": code,
                                "checked_at": checked_at,
                                "same_posting": True,
                                "evidence": "workday_cxs_list",
                                "terminal_host": host,
                                "terminal_domain": domain,
                                "warnings": [],
                            },
                        )
                    )
            return len(matches) - before

        first_pages: set[str] = set()
        term_sweep_failed = False
        # Leave one page for a targeted lookup when broad results fill the cap.
        for _ in range(WORKDAY_LIST_PAGE_CAP - bool(any(titles))):
            if not queue or not by_detail:
                break
            term, offset, total = queue.popleft()
            page = read_page(term, offset)
            if page is None:
                term_sweep_failed = True
                break
            code, page_total, postings = page
            record_matches(code, postings)
            if offset == 0:
                first_pages.add(term)
                total = page_total
            if offset + PAGE_SIZE < total:
                if len(postings) == PAGE_SIZE:
                    queue.append((term, offset + PAGE_SIZE, total))
                else:
                    # An unexpectedly short page leaves its remaining results unknown.
                    unfinished = "list_partial"

        if not term_sweep_failed:
            by_title: dict[str, set[tuple[bytes, ...]]] = defaultdict(set)
            for detail, rows in by_detail.items():
                for candidate in rows:
                    term = _workday_title_query(candidate)
                    if term:
                        by_title[term].add(detail)
            for title, details in by_title.items():
                if title in first_pages or not any(detail in by_detail for detail in details):
                    continue
                page = read_page(title, 0, exact_title=True)
                if page is None:
                    break
                first_pages.add(title)
                code, _, postings = page
                counts["exact_title_verified"] += record_matches(code, postings)

        counts["verified"] = len(matches)
        for rows in by_detail.values():
            for candidate in rows:
                if _workday_title_query(candidate) in first_pages:
                    reason = "list_absent"
                else:
                    reason = unfinished or (NOT_ATTEMPTED_BUDGET if queue else "list_unmatched")
                if reason == "list_absent":
                    counts["list_absent"] += 1
                matches.append(_skip(candidate, reason))
        return matches, counts


def fetch_destination_observation(
    url: str,
    client: httpx.Client,
    *,
    workday_checker: WorkdayLivenessChecker | None = None,
    allowed_board: tuple[str, str] | None = None,
    expected_title: str | None = None,
    forbidden_hosts: ForbiddenHosts | None = None,
    limits: RequestLimits | None = None,
    source: str = "workday",
) -> dict:
    if _workday_host(url):
        observation = (workday_checker or WorkdayLivenessChecker()).observe(
            url, client, expected_title=expected_title, source=source
        )
        # CXS has no HTML fallback; rescue needs positive same-posting evidence.
        return observation
    return inspect_destination(
        url,
        client,
        allowed_board=allowed_board,
        expected_title=expected_title,
        host_blocked=forbidden_hosts.blocked if forbidden_hosts else None,
        record_response=forbidden_hosts.record if forbidden_hosts and limits is None else None,
        stream=(
            (lambda target: limits.stream(client, target, source, forbidden_hosts))
            if limits is not None
            else None
        ),
    )


def fetch_url_liveness_status(
    url: str,
    client: httpx.Client,
    *,
    workday_checker: WorkdayLivenessChecker | None = None,
) -> LivenessStatus:
    return observation_liveness(
        fetch_destination_observation(
            url,
            client,
            workday_checker=workday_checker,
        )
    )


def _checked_batches(
    candidates: list[LivenessCandidate],
    *,
    checker: Callable[[LivenessCandidate], list[Check]],
    concurrency: int,
    batch_size: int,
    deadline: float,
    cooldown_until: Mapping[str, float],
    employer_retry_at: Callable[[str, float], float | None] | None = None,
    timing: LivenessTime | None = None,
) -> Iterator[list[Check]]:
    clusters = [_workday_cluster(candidate.apply_url) for candidate in candidates]
    hosts = [_host_key(candidate.apply_url) for candidate in candidates]
    slots: dict[str, dict[str, deque[int]]] = defaultdict(lambda: defaultdict(deque))
    followers: dict[str, deque[int]] = {}
    workday_ready: list[int] = []
    other_ready: list[int] = []
    cooling: list[tuple[float, int]] = []
    employer_waiting: set[int] = set()

    def ready(index: int) -> None:
        heappush(workday_ready if clusters[index] else other_ready, index)

    for index, (host, cluster) in enumerate(zip(hosts, clusters)):
        if host is None:
            ready(index)
        else:
            tenant = (urlsplit(candidates[index].apply_url).hostname or "") if cluster else host
            slots[host][tenant].append(index)
    for host, tenants in slots.items():
        queues = deque(tenants.values())
        ordered: deque[int] = deque()
        while queues:
            queue = queues.popleft()
            ordered.append(queue.popleft())
            if queue:
                queues.append(queue)
        followers[host] = ordered
        ready(ordered[0])

    prefer_workday = bool(workday_ready and (not other_ready or workday_ready[0] < other_ready[0]))

    workers = min(concurrency, batch_size)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending: dict[Future, int] = {}
        batch: list[Check] = []
        while workday_ready or other_ready or pending or cooling:
            now = monotonic()
            while cooling and cooling[0][0] <= now:
                _, index = heappop(cooling)
                if index in employer_waiting:
                    employer_waiting.remove(index)
                    queue = followers[hosts[index]]
                    queue.append(index)
                    if len(queue) == 1:
                        ready(index)
                else:
                    ready(index)
            while (
                (workday_ready or other_ready)
                and len(pending) < workers
                and len(batch) < batch_size
                and monotonic() < deadline
            ):
                use_workday = bool(workday_ready and (prefer_workday or not other_ready))
                index = heappop(workday_ready if use_workday else other_ready)
                prefer_workday = not use_workday
                if use_workday and employer_retry_at is not None:
                    resumes = employer_retry_at(candidates[index].apply_url, monotonic())
                    if resumes is not None:
                        # Let the next employer on the centre run while this one cools.
                        queue = followers[hosts[index]]
                        queue.popleft()
                        employer_waiting.add(index)
                        heappush(cooling, (resumes, index))
                        if queue:
                            ready(queue[0])
                        continue
                pending[executor.submit(checker, candidates[index])] = index

            next_ready = cooling[0][0] if cooling else deadline
            resumes_in_budget = next_ready < deadline and monotonic() < deadline
            if not pending:
                if batch:
                    # The caller writes and commits with no network work in flight.
                    for start in range(0, len(batch), batch_size):
                        yield batch[start : start + batch_size]
                    batch = []
                elif resumes_in_budget:
                    candidate_index = cooling[0][1]
                    timer = (
                        timing.measure(
                            _source_name(candidates[candidate_index]),
                            clusters[candidate_index],
                            "sleep",
                        )
                        if timing is not None
                        else nullcontext()
                    )
                    with timer:
                        sleep(max(0.0, next_ready - monotonic()))
                else:
                    break
                continue

            wait_seconds = (
                max(0.0, next_ready - monotonic())
                if resumes_in_budget and len(pending) < workers and len(batch) < batch_size
                else None
            )
            completed, _ = wait(pending, timeout=wait_seconds, return_when=FIRST_COMPLETED)
            for future in completed:
                index = pending.pop(future)
                host = hosts[index]
                if host is not None:
                    queue = followers[host]
                    queue.popleft()
                    if queue:
                        resumes_at = cooldown_until.get(host, 0.0)
                        if resumes_at > monotonic():
                            heappush(cooling, (resumes_at, queue[0]))
                        else:
                            ready(queue[0])
                try:
                    batch.extend(future.result())
                except Exception:
                    batch.append((candidates[index], "inconclusive", None))
        for start in range(0, len(batch), batch_size):
            yield batch[start : start + batch_size]


def _workday_scope(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    path = parts.path.split("/")
    site = path[4] if len(path) > 4 else "unknown"
    tenant, cluster, *_ = host.split(".")
    return f"{tenant}|{cluster}|{site}"


def _workday_tenant(candidate: LivenessCandidate) -> str | None:
    endpoints = cxs_endpoints(candidate.apply_url)
    if endpoints is None:
        return None
    return _workday_scope(endpoints[0])


def check_listing_liveness(
    session: Session,
    *,
    apply: bool = False,
    limit: int = DEFAULT_LIMIT,
    max_seconds: int = DEFAULT_MAX_SECONDS,
    concurrency: int = DEFAULT_CONCURRENCY,
    batch_size: int = BATCH_SIZE,
    commit_each_batch: bool = True,
    now: datetime | None = None,
    checker: Callable[[str], LivenessStatus] | None = None,
    freshness_mode: bool = False,
    rescue: bool = False,
    changed_slugs: set[str] | None = None,
) -> LivenessResult:
    """Refresh verification and apply proven closure/reopen in committed batches.

    Outline: select candidates, group same-board Workday rows into one list
    sweep (_workday_sweeps), then check them in concurrent batches
    (_checked_batches calling _observe). For each batch, _apply_checks writes
    the evidence when `apply` is set and _count_batch tallies it. Afterwards
    _account_unfinished records what the time budget or a rate limit left
    unchecked, and _finish_result fills in ages and the time breakdown.
    """
    _require_at_least_one(
        limit=limit, max_seconds=max_seconds, concurrency=concurrency, batch_size=batch_size
    )

    detected_at = now or datetime.now(timezone.utc)
    started = monotonic()
    deadline = started + max_seconds
    oldest_unselected: dict[str | None, datetime] = {}
    unselected_counts: dict[str | None, int] = {}
    # Freeze every value before a commit can expire ORM state supplied by a caller.
    candidates = (
        select_freshness_candidates(
            session,
            limit=limit,
            rescue=rescue,
            now=detected_at,
            oldest_unselected=oldest_unselected,
            unselected_counts=unselected_counts,
        )
        if freshness_mode or rescue
        else select_candidates(session, limit=limit)
    )
    result = LivenessResult()
    timing = LivenessTime()
    limits = RequestLimits(deadline, timing)
    workday_checker = WorkdayLivenessChecker(deadline, limits)
    forbidden_hosts = ForbiddenHosts()
    sweeps, followers = _workday_sweeps(
        candidates, enabled=freshness_mode and not rescue and checker is None
    )
    sweep_counts: dict[int, Counter[str]] = {}
    deferred: list[LivenessCandidate] = []
    processed: set[int] = set()
    checked_ids: set[int] = set()

    slugs = (
        dict(
            session.execute(
                select(models.Opportunity.id, models.Opportunity.slug).where(
                    models.Opportunity.id.in_([c.id for c in candidates])
                )
            ).all()
        )
        if changed_slugs is not None
        else {}
    )

    # Candidate selection and the script's SET start a transaction. Commit
    # before starting network work to preserve #224; each write also commits
    # before the scheduler resumes. Tests can opt out to keep fixture isolation.
    if candidates and commit_each_batch:
        session.commit()

    client_context = (
        public_client(headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT_SECONDS)
        if checker is None
        else nullcontext()
    )
    with client_context as client:
        observe = partial(
            _observe,
            client=client,
            checker=checker,
            sweeps=sweeps,
            sweep_counts=sweep_counts,
            limits=limits,
            workday_checker=workday_checker,
            forbidden_hosts=forbidden_hosts,
            timing=timing,
            rescue=rescue,
        )
        for batch in _checked_batches(
            [candidate for candidate in candidates if candidate.id not in followers],
            checker=observe,
            concurrency=concurrency,
            batch_size=batch_size,
            deadline=deadline,
            cooldown_until=ChainMap(workday_checker.cooldown_until, limits.cooldown_until),
            employer_retry_at=workday_checker.employer_retry_at if checker is None else None,
            timing=timing,
        ):
            checks = [(candidate, status) for candidate, status, _ in batch if status != "skipped"]
            observations = {
                candidate.id: observation
                for candidate, status, observation in batch
                if status != "skipped" and observation is not None
            }
            gone_ids = [candidate.id for candidate, status in checks if status == "closed"]
            rejected_closures: dict[int, str] = {}
            if apply and checks:
                closed_ids, reopened_ids, rejected_closures = _apply_checks(
                    session, checks, observations, gone_ids, detected_at, rescue=rescue
                )
                if commit_each_batch:
                    session.commit()
                if changed_slugs is not None:
                    changed_slugs.update(slugs[c.id] for c, _ in checks if c.id in slugs)
            else:
                closed_ids = set(gone_ids)
                reopened_ids = {
                    c.id
                    for c, status in checks
                    if rescue and status == "alive" and can_reopen(c, observations.get(c.id, {}))
                }

            result.gone += len(gone_ids)
            checked_ids.update(candidate.id for candidate, _ in checks)
            _count_batch(
                result,
                batch,
                processed=processed,
                deferred=deferred,
                closed_ids=closed_ids,
                reopened_ids=reopened_ids,
                rejected_closures=rejected_closures,
            )

    for source, count in limits.requests.items():
        result.by_source[source].requested = count
        result.requested += count
    for source, count in unselected_counts.items():
        result.not_attempted_budget += count
        result.by_source[
            source if source in SOURCE_CADENCE else "other"
        ].not_attempted_budget += count
    for tenant, count in workday_checker.requests.items():
        result.workday_tenants[tenant]["requested"] += count
    _account_unfinished(
        result,
        candidates,
        processed=processed,
        checked_ids=checked_ids,
        deferred=deferred,
        oldest_unselected=oldest_unselected,
        limits=limits,
        workday_checker=workday_checker,
        deadline=deadline,
    )
    if apply:
        contacted = {}
        if freshness_mode and not rescue and workday_checker.requests:
            for candidate in candidates:
                scope = _workday_tenant(candidate)
                if scope in workday_checker.requests:
                    contacted.setdefault(scope, candidate)
        if contacted:
            remember_workday_contact(session, list(contacted.values()), detected_at)
        if deferred:
            remember_rate_limit(session, deferred, detected_at)
        if commit_each_batch and (contacted or deferred):
            session.commit()

    return _finish_result(
        result,
        candidates,
        oldest_unselected=oldest_unselected,
        sweep_counts=sweep_counts,
        detected_at=detected_at,
        started=started,
        max_seconds=max_seconds,
        timing=timing,
    )


def _require_at_least_one(**values: int) -> None:
    for name, value in values.items():
        if value < 1:
            raise ValueError(f"{name} must be at least 1")


def _workday_sweeps(
    candidates: list[LivenessCandidate], *, enabled: bool
) -> tuple[dict[int, tuple[str, list[LivenessCandidate]]], set[int]]:
    """Group Workday candidates that share a board into one list sweep each.

    Returns the sweeps keyed by the first candidate's id (the one scheduled)
    and the ids of the other candidates on those boards, which the sweep
    covers and the scheduler skips.
    """
    boards: dict[str, list[LivenessCandidate]] = defaultdict(list)
    if enabled:
        for candidate in candidates:
            if candidate.source == "workday" and (endpoints := cxs_endpoints(candidate.apply_url)):
                boards[endpoints[0]].append(candidate)
    sweeps = {rows[0].id: (endpoint, rows) for endpoint, rows in boards.items() if len(rows) > 1}
    followers = {candidate.id for _, rows in sweeps.values() for candidate in rows[1:]}
    return sweeps, followers


def _observe(
    candidate: LivenessCandidate,
    *,
    client: httpx.Client | None,
    checker: Callable[[str], LivenessStatus] | None,
    sweeps: dict[int, tuple[str, list[LivenessCandidate]]],
    sweep_counts: dict[int, Counter[str]],
    limits: RequestLimits,
    workday_checker: WorkdayLivenessChecker,
    forbidden_hosts: ForbiddenHosts,
    timing: LivenessTime,
    rescue: bool,
) -> list[Check]:
    """Check one scheduled candidate (or its whole Workday sweep); runs in a worker thread."""
    if checker is not None:
        # Injected statuses alone carry no positive HTTP evidence.
        status = checker(candidate.apply_url)
        return [(candidate, status if status in {"alive", "closed"} else "inconclusive", None)]
    cluster = _workday_cluster(candidate.apply_url)
    sweep = sweeps.get(candidate.id)
    if cluster is not None and workday_checker.blocked(candidate.apply_url):
        return [_skip(row, NOT_ATTEMPTED_CIRCUIT) for row in (sweep[1] if sweep else [candidate])]
    if cluster is None and limits.deferred(_host_key(candidate.apply_url)):
        return [_skip(candidate, RATE_LIMIT_DEFERRED)]
    if sweep is not None:
        checks, counts = workday_checker.sweep(client, *sweep)
        sweep_counts[candidate.id] = counts
        return checks
    if rescue:
        # Rescue is serial in the worker, at most one posting per second.
        with timing.measure(_source_name(candidate), cluster, "sleep"):
            sleep(RESCUE_DELAY_SECONDS)
    board = (
        (candidate.ats_type, candidate.ats_board_id)
        if candidate.ats_type and candidate.ats_board_id
        else None
    )
    observation = fetch_destination_observation(
        candidate.apply_url,
        client,
        workday_checker=workday_checker,
        allowed_board=board,
        expected_title=candidate.title,
        forbidden_hosts=forbidden_hosts,
        limits=limits,
        source=_source_name(candidate),
    )
    reason = observation.get("failure_reason")
    if reason == "skipped_403" or (reason == RATE_LIMIT_DEFERRED and cluster is not None):
        return [_skip(candidate, NOT_ATTEMPTED_CIRCUIT)]
    if reason == RATE_LIMIT_DEFERRED:
        return [_skip(candidate, RATE_LIMIT_DEFERRED)]
    if reason == "lock_or_budget" and cluster is not None:
        return [_skip(candidate, NOT_ATTEMPTED_BUDGET)]
    return [(candidate, observation_liveness(observation), observation)]


def _apply_checks(
    session: Session,
    checks: list[tuple[LivenessCandidate, CheckStatus]],
    observations: dict[int, dict],
    gone_ids: list[int],
    detected_at: datetime,
    *,
    rescue: bool,
) -> tuple[set[int], set[int], dict[int, str]]:
    """Write one batch: stamp the check, store observations, reopen, close.

    Returns the ids the database actually closed and reopened, and the reason
    for each closure it refused. The caller commits.
    """
    closed_ids: set[int] = set()
    reopened_ids: set[int] = set()
    stamp_checked(session, [candidate.id for candidate, _ in checks], detected_at)
    store_observations(session, checks, observations, detected_at)
    reopen_verified(
        session,
        checks,
        observations,
        detected_at,
        rescue=rescue,
        confirmed_ids=reopened_ids,
    )
    expected_urls = {c.id: c.apply_url for c, status in checks if status == "closed"}
    mark_closed(
        session,
        opportunity_ids=gone_ids,
        detected_at=detected_at,
        expected_urls=expected_urls,
        confirmed_ids=closed_ids,
    )
    rejected_closures = closure_rejection_reasons(
        session,
        {key: url for key, url in expected_urls.items() if key not in closed_ids},
        detected_at,
    )
    return closed_ids, reopened_ids, rejected_closures


def _record_circuit_skip(result: LivenessResult, candidate: LivenessCandidate) -> None:
    result.not_attempted_circuit += 1
    result.by_source[_source_name(candidate)].not_attempted_circuit += 1


def _record_tenant(
    result: LivenessResult,
    candidate: LivenessCandidate,
    status: CheckStatus,
    reason: str | None,
) -> None:
    tenant = _workday_tenant(candidate)
    if tenant is None:
        return
    outcome = {
        "alive": "verified",
        "closed": "absent",
        "inconclusive": f"inconclusive_{reason or 'other'}",
        "skipped": reason or NOT_ATTEMPTED_BUDGET,
    }[status]
    result.workday_tenants[tenant][outcome] += 1


def _count_batch(
    result: LivenessResult,
    batch: list[Check],
    *,
    processed: set[int],
    deferred: list[LivenessCandidate],
    closed_ids: set[int],
    reopened_ids: set[int],
    rejected_closures: dict[int, str],
) -> None:
    """Add one batch to the run totals and to each source's totals."""
    for candidate, status, observation in batch:
        processed.add(candidate.id)
        reason = observation.get("failure_reason") if observation else None
        if status == "inconclusive":
            reason = _inconclusive_reason(observation)
        if reason == RATE_LIMIT_DEFERRED:
            reason = NOT_ATTEMPTED_CIRCUIT
            deferred.append(candidate)
        _record_tenant(result, candidate, status, reason)
        if reason == NOT_ATTEMPTED_CIRCUIT:
            _record_circuit_skip(result, candidate)
            continue
        counts = result.by_source[_source_name(candidate)]
        if reason == NOT_ATTEMPTED_BUDGET:
            result.not_attempted_budget += 1
            counts.not_attempted_budget += 1
        for total in (result, counts):
            if status == "skipped":
                total.skipped += 1
                total.reasons[observation["failure_reason"]] += 1
                continue
            total.scanned += 1
            total.reopened += candidate.id in reopened_ids
            if status == "alive":
                total.alive += 1
            elif status == "closed":
                if candidate.id in closed_ids:
                    total.closed += 1
                else:
                    total.not_applied += 1
                    total.not_applied_reasons[rejected_closures[candidate.id]] += 1
            else:
                total.inconclusive += 1
                total.reasons[_inconclusive_reason(observation)] += 1


def _account_unfinished(
    result: LivenessResult,
    candidates: list[LivenessCandidate],
    *,
    processed: set[int],
    checked_ids: set[int],
    deferred: list[LivenessCandidate],
    oldest_unselected: dict[str | None, datetime],
    limits: RequestLimits,
    workday_checker: WorkdayLivenessChecker,
    deadline: float,
) -> None:
    """Record candidates that were blocked or outside the budget.

    Unchecked candidates also count toward each source's oldest due listing.
    """
    cutoff = min(monotonic(), deadline)
    for candidate in candidates:
        if candidate.id not in processed:
            limited = (
                workday_checker.blocked(candidate.apply_url, at=cutoff)
                if _workday_host(candidate.apply_url)
                else limits.deferred(_host_key(candidate.apply_url), at=cutoff)
            )
            if limited:
                _record_circuit_skip(result, candidate)
                if _workday_host(candidate.apply_url) is None:
                    deferred.append(candidate)
            else:
                result.timed_out = True
                result.not_attempted_budget += 1
                result.by_source[_source_name(candidate)].not_attempted_budget += 1
            reason = NOT_ATTEMPTED_CIRCUIT if limited else NOT_ATTEMPTED_BUDGET
            _record_tenant(result, candidate, "skipped", reason)
        if candidate.id not in checked_ids and candidate.due_at is not None:
            due_at = oldest_unselected.get(candidate.source, candidate.due_at)
            oldest_unselected[candidate.source] = min(due_at, candidate.due_at)
        result.by_source.setdefault(_source_name(candidate), LivenessSourceCounts())


def _finish_result(
    result: LivenessResult,
    candidates: list[LivenessCandidate],
    *,
    oldest_unselected: dict[str | None, datetime],
    sweep_counts: dict[int, Counter[str]],
    detected_at: datetime,
    started: float,
    max_seconds: int,
    timing: LivenessTime,
) -> LivenessResult:
    """Fill in oldest-due ages, Workday list counts, timeout and time breakdowns."""
    for source, due_at in oldest_unselected.items():
        counts = result.by_source[source if source in SOURCE_CADENCE else "other"]
        age = (detected_at - due_at).total_seconds() / 3600
        counts.oldest_due_hours = max(counts.oldest_due_hours, age)
    for counts in sweep_counts.values():
        result.workday_list.update(counts)
    result.elapsed_seconds = monotonic() - started
    result.timed_out |= bool(candidates) and result.elapsed_seconds >= max_seconds
    result.source_time = {source: timing.totals(source=source) for source in result.by_source}
    clusters = {_workday_cluster(candidate.apply_url) for candidate in candidates}
    clusters.update(cluster for _, cluster, _ in timing.intervals)
    result.workday_cluster_time = {
        cluster: timing.totals(cluster=cluster) for cluster in clusters if cluster is not None
    }
    result.total_time = timing.totals()
    return result
