"""Per-crawl robots cache. RFC 9309 unavailable/unreachable rules fail safely."""

from collections.abc import Callable
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from crawlers.common import USER_AGENT

# A longer pause between pages cannot fit in a crawl, so the site is left alone.
MAX_CRAWL_DELAY_SECONDS = 60.0


class RobotsCache:
    def __init__(self, request: Callable[[str], httpx.Response]) -> None:
        self.request = request
        self._hosts: dict[str, RobotFileParser | bool | None] = {}

    def allowed(self, url: str) -> bool:
        return self.decision(url) == "allowed"

    def decision(self, url: str) -> str:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._hosts:
            self._hosts[origin] = self._load(origin)
        policy = self._hosts[origin]
        if policy is None:
            return "unreachable"
        if self.delay(url) > MAX_CRAWL_DELAY_SECONDS:
            return "disallowed"
        return "allowed" if policy is True or policy.can_fetch(USER_AGENT, url) else "disallowed"

    def delay(self, url: str) -> float:
        parts = urlsplit(url)
        policy = self._hosts.get(f"{parts.scheme}://{parts.netloc}")
        if isinstance(policy, RobotFileParser):
            delay = max(1.0, policy.crawl_delay(USER_AGENT) or policy.crawl_delay("*") or 1)
            rate = policy.request_rate(USER_AGENT) or policy.request_rate("*")
            return max(delay, rate.seconds / rate.requests) if rate and rate.requests else delay
        return 1.0

    def _load(self, origin: str) -> RobotFileParser | bool | None:
        url = origin + "/robots.txt"
        try:
            # RFC 9309 permits robots redirects, including across authorities.
            for _ in range(6):
                response = self.request(url)
                if response.status_code in {301, 302, 303, 307, 308}:
                    target = urljoin(url, response.headers.get("Location", ""))
                    if target == url or urlsplit(target).scheme not in {"http", "https"}:
                        return None
                    url = target
                    continue
                if 400 <= response.status_code < 500:
                    return True
                if response.status_code != 200:
                    return None
                # A 200 challenge/error document is not an empty robots policy.
                if (
                    "html" in response.headers.get("content-type", "").lower()
                    or "<html" in response.text.lower()
                    or "<!doctype" in response.text.lower()
                ):
                    return None
                policy = RobotFileParser()
                policy.parse(response.text.splitlines())
                return policy
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return None
        return None
