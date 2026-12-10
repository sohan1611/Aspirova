"""Probe public routes from a datacenter runner with ordinary visitor headers."""

import json
import os
from http.client import HTTPException
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PAGES = ("/", "/jobs", "/internships", "/calendar", "/pricing")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Report the original response and keep every GET in the paced sequence.
        return None


def classify(
    status: int | None, cf_mitigated: str = "", body: bytes = b""
) -> tuple[str, bool]:
    if status is None:
        return "connection error", True
    if status == 200:
        return "ok", False
    if status == 403 and (
        cf_mitigated.strip().lower() == "challenge"
        or b"/cdn-cgi/challenge-platform/" in body.lower()
    ):
        return "challenged — expected for GitHub's datacenter IPs", False
    if status == 429:
        return "rate limited", True
    return "error", 500 <= status < 600


def main() -> int:
    site = os.environ.get("SMOKE_SITE_URL", "https://www.aspirova.org").rstrip("/")
    api = os.environ.get("SMOKE_API_URL", "https://aspirova-api.onrender.com").rstrip("/")
    opener = build_opener(NoRedirects())
    rows = []
    failed = False

    def probe(base: str, path: str, *, discover: bool = False) -> bytes:
        nonlocal failed
        if rows:
            sleep(1)
        request = Request(f"{base}{path}", headers={"User-Agent": USER_AGENT})
        status = None
        slug_data = b""
        try:
            try:
                response = opener.open(request, timeout=20)
            except HTTPError as error:
                response = error
            with response:
                status = response.status
                mitigated = response.headers.get("cf-mitigated", "")
                body = b""
                if status == 403 and mitigated.strip().lower() != "challenge":
                    body = response.read(65_536)
                result, fatal = classify(status, mitigated, body)
                if discover and status == 200:
                    slug_data = response.read()
        except (OSError, HTTPException):
            result, fatal = classify(None)
        failed |= fatal
        service = "API" if base == api else "Frontend"
        rows.append(f"| {service} `{path}` | {status or '—'} | {result} |")
        return slug_data

    for path in PAGES:
        probe(site, path)
    feed = probe(api, "/feed?limit=1", discover=True)
    try:
        slug = json.loads(feed)["items"][0]["slug"]
    except (ValueError, KeyError, IndexError, TypeError):
        slug = None
    if isinstance(slug, str) and slug:
        probe(site, f"/opportunity/{quote(slug, safe='')}")
    else:
        rows.append("| Frontend `/opportunity/<slug>` | — | skipped (no feed slug) |")
    probe(api, "/health")

    table = [
        "## Visitor canary",
        "",
        "| Probe | HTTP | Result |",
        "| --- | ---: | --- |",
    ]
    summary = "\n".join([*table, *rows]) + "\n"
    print(summary, end="")
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a", encoding="utf-8") as output:
            output.write(summary)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
