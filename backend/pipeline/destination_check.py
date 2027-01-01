"""Bounded destination observations, used only by the existing liveness job."""

import re
import socket
from contextlib import AbstractContextManager
from html import unescape
from datetime import datetime, timezone
from time import monotonic
from typing import Callable
from urllib.parse import SplitResult, parse_qs, urljoin, urlsplit

import httpx

from core.destination_facts import (
    ATS,
    ats_board,
    board_matches_company,
    matches,
    public_host,
    registrable_domain,
    url_key,
)
from core.public_http import is_public_address
from core.scan_text import replace_tags

MAX_REDIRECT_HOPS = 5
MAX_BODY_BYTES = 65536
MAX_CHECK_SECONDS = 20
_LOGIN = re.compile(r"(?:^|/)(?:login|log-in|signin|sign-in|sign_in|auth|sso)(?:[./]|$)", re.I)
_LOGIN_HOST = re.compile(r"(?:^|\.)(?:login|log-in|signin|sign-in|auth|sso)(?:\.|$)", re.I)
_PARKED = re.compile(
    r"(?:this domain (?:is |name is )?for sale|buy this domain|domain (?:is )?parked|"
    r"sedoparking\.com|parkingcrew\.net)",
    re.I,
)
_EXPIRED_POSTING = re.compile(
    r"\b(?:"
    r"(?:this|the) (?:job(?: posting| listing)?|position|vacancy|opportunity) "
    r"(?:has expired|is (?:closed|expired|no longer (?:open|available|active|accepting applications)))"
    r"|we are no longer accepting applications|applications (?:are|have) closed"
    r")\b",
    re.I,
)
_JOBICY_LISTING = re.compile(r"/jobs/\d+(?:-[^/]+)?/?")
_NON_VISIBLE_HTML = re.compile(r"<(script|style|template)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_JOBICY_EXPIRED = re.compile(
    r"\b(?:this |the )?job(?: posting| listing)? (?:has expired|(?:is )?expired|"
    r"(?:is )?no longer available)\b"
)
# These hosts keep the page of an unlisted job, and mark only those pages noindex.
_UNLISTED_NOINDEX_HOSTS = {"jobs.lever.co", "jobs.eu.lever.co", "jobs.ashbyhq.com"}
_NOINDEX = re.compile(r"""<meta\s[^>]*name=["']robots["'][^>]*content=["'][^"']*noindex""", re.I)
_GREENHOUSE_HOSTS = frozenset(
    {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "boards.eu.greenhouse.io",
        "job-boards.eu.greenhouse.io",
    }
)
_JOBICY_HOSTS = frozenset({"jobicy.com", "www.jobicy.com"})
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
# Too common to show that a page carries a listing's title.
_TITLE_STOP_WORDS = frozenset({"a", "an", "and", "at", "for", "in", "of", "the", "to", "with"})


class CheckBudgetExceeded(Exception):
    """The check could not start a request within its time budget."""


class RateLimitDeferred(Exception):
    """The destination is cooling down or its rate-limit circuit is open."""


class ForbiddenHostSkipped(Exception):
    """The destination has returned a burst of 403 responses in this run."""


def public_dns(host: str, port: int) -> bool:
    """Reject private DNS answers too; never send a request to a known internal host."""
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return bool(answers) and all(is_public_address(answer[4][0]) for answer in answers)
    except (OSError, ValueError):
        return False


def is_login(url: str, body: str = "") -> bool:
    parts = urlsplit(url)
    if _LOGIN.search(parts.path) or _LOGIN_HOST.search(parts.hostname or ""):
        return True
    # Login navigation or isolated sign-in wording is not an authentication wall.
    return any(
        re.search(r"<(?:input|button)\b", form, re.I)
        and re.search(r"\b(?:sign[- ]?in|log[- ]?in|login)\b", form, re.I)
        for form in re.findall(r"<form\b[^>]*>.*?</form\s*>", body, re.I | re.S)
    )


def _body_words(body: str) -> str:
    return " ".join(re.findall(r"\w+", unescape(replace_tags(body, " ")).casefold()))


def observation_liveness(observation: dict) -> str:
    if observation["status"] == "gone":
        return "closed"
    if observation["status"] == "alive":
        return "alive"
    return "inconclusive"


def inspect_destination(
    url: str,
    client: httpx.Client,
    *,
    max_hops: int = MAX_REDIRECT_HOPS,
    resolve: Callable[[str, int], bool] = public_dns,
    request_url: str | None = None,
    request: Callable[[str], httpx.Response | None] | None = None,
    stream: Callable[[str], AbstractContextManager[httpx.Response]] | None = None,
    allowed_board: tuple[str, str] | None = None,
    expected_title: str | None = None,
    valid_response: Callable[[httpx.Response], bool] | None = None,
    host_blocked: Callable[[str], bool] | None = None,
    record_response: Callable[[str, int], None] | None = None,
) -> dict:
    """Record terminal evidence; stop before fetching unsafe/unrelated redirects.

    Hop records contain hosts/domains/statuses only, never query tokens or addresses.
    An unrelated Location is recorded as the observed target, not a checked page.

    Each hop runs safety checks (valid public host, no loop, not a blocked
    host, inside the time budget, resolves to a public address), fetches at
    most MAX_BODY_BYTES (_fetch), then classifies the response: 401/403/429
    (_record_blocked), 404/410 gone, a redirect to follow or refuse
    (_redirect_target), or a final page (_classify_page).
    """
    if not 0 <= max_hops <= MAX_REDIRECT_HOPS:
        raise ValueError("max_hops must be between 0 and 5")
    result = {
        "url_key": url_key(url),
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "status": "unknown",
        "http_status": None,
        "warnings": [],
        "hops": [],
        "terminal_host": None,
        "terminal_domain": None,
    }
    current = request_url or url
    visited: set[str] = set()
    started = monotonic()
    if not public_host(url):
        return {**result, "status": "invalid", "warnings": ["invalid_url"]}
    for hop in range(max_hops + 1):
        host = public_host(current)
        if not host:
            result["warnings"].append("invalid_redirect")
            return result
        result.update(terminal_host=host, terminal_domain=registrable_domain(host))
        if current in visited:
            result["warnings"].append("redirect_loop")
            return result
        visited.add(current)
        parts = urlsplit(current)
        if host_blocked is not None and host_blocked(host):
            result["failure_reason"] = "skipped_403"
            return result
        if monotonic() - started >= MAX_CHECK_SECONDS:
            result["failure_reason"] = "lock_or_budget"
            result["warnings"].append("unreachable_or_private")
            return result
        if not resolve(
            parts.hostname or host, parts.port or (443 if parts.scheme == "https" else 80)
        ):
            result["warnings"].append("unreachable_or_private")
            return result
        try:
            if host_blocked is not None and host_blocked(host):
                result["failure_reason"] = "skipped_403"
                return result
            fetched = _fetch(current, client, request=request, stream=stream, started=started)
            if fetched is None:
                return result
            response, body = fetched
            code = response.status_code
            result["http_status"] = code
            result["hops"].append(
                {"host": host, "domain": registrable_domain(host), "status": code}
            )
            if record_response is not None:
                record_response(host, code)
            if code == 401:
                result.update(status="sign_in_required")
                return result
            if code in {403, 429}:
                _record_blocked(result, current, response, body, code)
                return result
            if code in {404, 410}:
                result.update(status="gone")
                return result
            if code >= 400:
                return result
            if code in _REDIRECT_CODES:
                target = _redirect_target(
                    result,
                    current,
                    response,
                    host=host,
                    parts=parts,
                    allowed_board=allowed_board,
                    last_hop=hop == max_hops,
                )
                if target is None:
                    return result
                current = target
                continue
            _classify_page(
                result,
                response,
                body,
                url=url,
                request_url=request_url,
                current=current,
                parts=parts,
                host=host,
                code=code,
                valid_response=valid_response,
                expected_title=expected_title,
            )
            return result
        except (httpx.InvalidURL, httpx.UnsupportedProtocol, httpx.RemoteProtocolError):
            result["warnings"].append("invalid_redirect")
            return result
        except httpx.TimeoutException:
            result["failure_reason"] = "timeout"
            return result
        except RateLimitDeferred:
            result["failure_reason"] = "deferred_rate_limited"
            return result
        except ForbiddenHostSkipped:
            result["failure_reason"] = "skipped_403"
            return result
        except CheckBudgetExceeded:
            result["failure_reason"] = "lock_or_budget"
            return result
        except httpx.RequestError:
            return result
    return result


def _fetch(
    current: str,
    client: httpx.Client,
    *,
    request: Callable[[str], httpx.Response | None] | None,
    stream: Callable[[str], AbstractContextManager[httpx.Response]] | None,
    started: float,
) -> tuple[httpx.Response, str] | None:
    """GET one hop without following redirects; returns (response, capped body).

    None means the injected `request` declined to make the request.
    """
    if request is not None:
        response = request(current)
        if response is None:
            return None
        body = response.text[:MAX_BODY_BYTES]
    else:
        # A streaming cap prevents giant/dripping parked pages occupying a worker.
        stream_response = (
            stream(current)
            if stream is not None
            else client.stream("GET", current, follow_redirects=False)
        )
        with stream_response as response:
            data = bytearray()
            # A terminal status is enough even if its error body stalls.
            if response.status_code not in {404, 410}:
                for chunk in response.iter_bytes(chunk_size=4096):
                    data.extend(chunk[: MAX_BODY_BYTES - len(data)])
                    if len(data) >= MAX_BODY_BYTES or monotonic() - started >= MAX_CHECK_SECONDS:
                        break
            body = data.decode("utf-8", errors="replace")
    return response, body


def _record_blocked(
    result: dict, current: str, response: httpx.Response, body: str, code: int
) -> None:
    """Classify a 403/429: a login wall when it points at sign-in, else blocked."""
    # These responses often mean bot protection/rate limiting, not auth.
    # Some sites include an authentication Location even on a 403.
    location = response.headers.get("location")
    target = urljoin(current, location) if location else None
    target_host = public_host(target) if target else None
    if target_host and is_login(target):
        result.update(terminal_host=target_host, terminal_domain=registrable_domain(target_host))
        result.update(status="sign_in_required")
        result["warnings"].append("login_wall")
    elif is_login(current, body):
        result.update(status="sign_in_required")
        result["warnings"].append("login_wall")
    else:
        result["warnings"].append(f"blocked_{code}")


def _redirect_target(
    result: dict,
    current: str,
    response: httpx.Response,
    *,
    host: str,
    parts: SplitResult,
    allowed_board: tuple[str, str] | None,
    last_hop: bool,
) -> str | None:
    """The redirect target to fetch next, or None after recording why not.

    A redirect is followed only within the same site or the same ATS board
    (or the company's own board, or Greenhouse's soft-404 page), never to a
    login page, never from https down to http, and at most MAX_REDIRECT_HOPS.
    """
    location = response.headers.get("location")
    if not location:
        result["warnings"].append("redirect_without_location")
        return None
    target = urljoin(current, location)
    target_host = public_host(target)
    result.update(terminal_host=target_host, terminal_domain=registrable_domain(target_host))
    if not target_host:
        result["warnings"].append("invalid_redirect")
        return None
    if is_login(target):
        result.update(status="sign_in_required")
        result["warnings"].append("login_wall")
        return None
    # Compare board identities on shared ATS domains, not just their eTLD+1.
    board, target_board = ats_board(current), ats_board(target)
    same_board = bool(board and board == target_board)
    tied_board = bool(allowed_board and board_matches_company(target_board, *allowed_board))
    greenhouse_soft_404 = bool(
        host in _GREENHOUSE_HOSTS
        and target_host in _GREENHOUSE_HOSTS
        and "true" in parse_qs(urlsplit(target).query).get("error", [])
    )
    same_site = (
        registrable_domain(host) == registrable_domain(target_host)
        and registrable_domain(host) is not None
    )
    shared_ats = any(matches(host, domain) or matches(target_host, domain) for domain in ATS)
    if parts.scheme == "https" and urlsplit(target).scheme == "http":
        result["warnings"].append("redirect_downgrade")
        return None
    if not (same_board or tied_board or greenhouse_soft_404) and (
        not same_site or (shared_ats and (not board or board != target_board))
    ):
        result["warnings"].append("redirect_unrelated")
        return None
    if last_hop:
        result["warnings"].append("redirect_limit")
        return None
    return target


def _classify_page(
    result: dict,
    response: httpx.Response,
    body: str,
    *,
    url: str,
    request_url: str | None,
    current: str,
    parts: SplitResult,
    host: str,
    code: int,
    valid_response: Callable[[httpx.Response], bool] | None,
    expected_title: str | None,
) -> None:
    """Classify a final (non-redirect, below 400) page into `result`.

    Login wall, parked domain, Greenhouse's error page, an expired Jobicy
    copy, or alive. Alive pages with an expected title also record
    `same_posting` (_record_title_match).
    """
    if is_login(current, body):
        result.update(status="sign_in_required")
        result["warnings"].append("login_wall")
    elif _PARKED.search(body):
        result["warnings"].append("parked")
    elif 200 <= code < 300:
        if host in _GREENHOUSE_HOSTS and ("true" in parse_qs(parts.query).get("error", [])):
            result.update(status="gone")
        elif (
            host in _JOBICY_HOSTS
            and urlsplit(url).hostname in _JOBICY_HOSTS
            and _JOBICY_LISTING.fullmatch(parts.path)
            and parts.path.rstrip("/") == urlsplit(url).path.rstrip("/")
            and _JOBICY_EXPIRED.search(_body_words(_NON_VISIBLE_HTML.sub(" ", body)))
        ):
            result.update(status="gone", warnings=["expired_copy"])
        else:
            if valid_response is not None and not valid_response(response):
                result["failure_reason"] = "parse_or_shape"
                return
            result.update(status="alive")
            if expected_title:
                _record_title_match(result, expected_title, body, current, request_url or url)


def _record_title_match(
    result: dict, expected_title: str, body: str, current: str, requested: str
) -> None:
    """Mark an alive page expired, or record whether it is the exact posting."""
    words = set(re.findall(r"[a-z0-9]+", expected_title.casefold())) - _TITLE_STOP_WORDS
    title_text = " ".join(re.findall(r"\w+", expected_title.casefold()))
    body_text = _body_words(body)
    if _EXPIRED_POSTING.search(body_text):
        result.update(status="unknown", warnings=["expired_copy"])
        return
    # Require the exact posting path and its title. A redirect
    # to a careers index or recycled generic page is no rescue.
    # Lever and Ashby keep the page of a job its company took off the public list, and mark
    # it noindex. Reopening from that page undid a correct closure until the next crawl.
    unlisted = urlsplit(current).hostname in _UNLISTED_NOINDEX_HOSTS and _NOINDEX.search(body)
    result["same_posting"] = bool(
        not unlisted
        and len(words) >= 2
        and f" {title_text} " in f" {body_text} "
        and urlsplit(current).path.rstrip("/") == urlsplit(requested).path.rstrip("/")
        and urlsplit(current).query == urlsplit(requested).query
    )
