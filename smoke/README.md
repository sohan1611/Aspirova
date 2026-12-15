# Production smoke checks

Small, anonymous, read-only canaries for the public Cloudflare Workers frontend and Render API.
This folder has its own uv environment; backend/frontend dependencies are untouched.

The checks cover API health (one cold-start retry after 20 seconds), home search
or the primary browse CTA, horizontal overflow on home, and uncaught JavaScript
errors on every browser page. They also check for at least five cards each on
internships and jobs with
honest labels (no "Verified"/"Official"-style badges; "New" only next to a source
"Posted" date, never a crawler "Seen" date), the first internship's detail title,
external Apply href and its "Opens … Aspirova never handles your application."
disclosure naming the same host the Apply link goes to, calendar entries and
the drawer's HTTPS official source, calendar JSON/API coverage reconciliation,
Free/Pro pricing without ₹399, XML sitemap,
and robots.txt. Detail JSON-LD presence is recorded, not required: the frontend
intentionally omits it for listings without complete eligible JobPosting metadata.

Every page check runs at desktop **1280×800** and mobile **390×844**. A normal run
makes **14 page visits** plus five HTTP checks (one extra health request on retry,
plus release and calendar coverage polls while waiting for deploys).
`SMOKE_PAGE_INTERVAL_SECONDS` sets the minimum time between the starts of browser
navigations across the session and defaults to **4 seconds**. Browser visits are
limited to the pages listed above.

Install once, then run (this contacts production by default):

```sh
cd smoke
uv sync
uv run playwright install --with-deps chromium
uv run pytest -m "not ratelimit" -v
```

Override `SMOKE_SITE_URL` (default `https://www.aspirova.org`) and `SMOKE_API_URL`
(default `https://aspirova-api.onrender.com`) to target another environment.
Use `uv run pytest -v -s` to see the informational JSON-LD result for passing tests.

## Release checks

The Cloudflare deploy workflow calls this suite as a release gate. Smoke checks
out the expected commit and verifies that the full SHA is served by both
`HEAD /about` and `GET /` in `X-Aspirova-Release`. It adds a fresh cache-busting
query string to each round and polls every **20 seconds** for up to **8 minutes**.
Set `SMOKE_EXPECTED_SHA` for a local check or `expected_sha` on manual dispatch.
With an empty SHA, the stamp check is skipped and checkout uses the workflow run's
SHA. All normal runs inspect the home HTML for the `__name(` regression.

## Opt-in rate-limit check

On manual dispatch, set `verify_rate_limit` to run this check after the main suite.
Locally, use `uv run pytest -m ratelimit -v -s` to run the burst by itself and view
the result. It sends up to 140 sequential GETs to `/about?rl=<n>` and stops at
the first 429, logging how many requests it took and the response diagnostics.
It blocks the runner IP for about 10 seconds and is excluded from scheduled,
post-deploy, and default local runs.

## Safety and failure evidence

The suite **must stay anonymous and read-only**. Each test uses a fresh context:
no saved cookies, authentication, sign-in, or form submissions. Apply/source links
are inspected and never clicked. Browser requests other than GET/HEAD/OPTIONS are
blocked, including automatic opportunity view-tracking POSTs; service workers are
disabled so writes cannot bypass the guard. Speculative Next/browser prefetches
are blocked to avoid unnecessary renders. A future consent banner may only be
declined, never accepted for non-essential cookies.

On failure, `artifacts/` receives a per-test PNG and console log (including page
errors and the assertion). HTTP-only failures get a local diagnostic screenshot;
if browser setup itself fails, only a diagnostic log can be saved. Artifacts are
git-ignored and uploaded for seven days by the workflow. A 403 or 429 on a page
navigation or HTTP check fails immediately and includes the status, URL, the first
300 body characters, and `server`, `cf-ray`, `cf-mitigated`, `retry-after`,
`content-type`, `x-opennext`, and `x-aspirova-release` in the assertion and log.
For example, `server=cloudflare` with a missing `x-opennext` points to an edge block.

The workflow runs every six hours at minute 17 UTC, on manual dispatch, and after
a successful Cloudflare deploy. GitHub's failed-workflow notifications are the
alert. See the [release and rollback runbook](../frontend/RELEASE.md).

## Public accessibility audit

The [GitHub Actions audit](../.github/workflows/a11y-audit.yml) runs on Linux on
Mondays at 03:30 UTC, on manual dispatch, and on pull requests that change the
audit or its workflow. It checks 14 public pages with axe-core 4.10.3 at five
viewport sizes, including 640×400 as the 200% zoom equivalent of 1280×800.
The report also records overflow, targets under 24 CSS pixels, reduced-motion
animations, and the first 15 keyboard focus stops on the home page.

Read the run summary and download `a11y-report.json` from the workflow artifact.
With Chromium installed, run `uv run python -m a11y.audit` from `smoke/` with
`AXE_PATH` set to the installed `axe.min.js`. Findings are report-only by default.
Pass `--fail-on critical` or `--fail-on serious` to fail at that impact or higher.

## Calendar coverage

The coverage check compares `/calendar/coverage` to the actual source-row count in
`backend/data/hiring_calendar_2027.json` at the checked-out commit. The eight
buckets must sum to the source rows, metadata gaps and unexplained rows must be
empty, and some programmes must be published. Pending imports are recorded in
test output and failure context and are allowed immediately after deploy. The
daily refresh gates those after import.
Source rows track programmes, not a count of open opportunities. See the
[CAL-04 audit](../docs/audits/2026-11-17-cal-04-calendar-reconciliation.md).

Before comparing counts, the canary waits up to **360 seconds**, polling every
**20 seconds**, for a 200 coverage response whose `source_digest` matches both
checked-out calendar JSON files. Cloudflare Workers and Render deploy independently.
The frontend can finish while the API still serves the preceding source data or
returns 404 for a newly added endpoint. Connection failures are failed polls too.
A wait logs elapsed seconds and poll count; a timeout reports the expected digest,
last HTTP status and last digest, and points to the Render deploy. A matching
response is checked immediately, so genuine coverage failures still fail.

The digest is the first 16 hex characters of SHA-256 over canonical source JSON,
a single newline byte, then canonical metadata JSON. Each object is encoded with
`json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
and UTF-8, so formatting and line endings do not affect deployment identity.
This remains anonymous and read-only; it never triggers a deploy or import.

The pure comparison cases in `tests/test_calendar_coverage.py` run without network
or browser fixtures: `uv run pytest tests/test_calendar_coverage.py`.

Offline code checks: `uv run ruff check .` and `uv run black --check .`.

## WAF bypass header (optional)

Some GitHub-hosted runners leave through AWS addresses. The zone's "Challenge
cloud-hosted scrapers" rule then serves those runners a managed challenge (HTTP 403,
`cf-mitigated: challenge`), and every page check fails although the site is fine.

When the repository secret `SMOKE_BYPASS_TOKEN` is set, the suite sends
`X-Aspirova-Smoke: <token>` on requests to the site's own origin only. Third-party hosts
and the API never receive it. To make the zone honour it, append this to that rule's
expression in Cloudflare (Security → WAF → Custom rules):

    and not any(http.request.headers["x-aspirova-smoke"][*] eq "<token>")

Use a long random value, for example from `openssl rand -hex 32`, and rotate it in both
places together. Leave the rate-limit rule alone: `test_ratelimit.py` never sends the
header, so it still exercises that rule.

Since 2026-12-15 the same rule also skips the site's own static files, so a separate
static host can copy them (see "Optional static asset host" in `frontend/RELEASE.md`):

    and not starts_with(http.request.uri.path, "/_next/static/")

Pages are still challenged. If no separate static host is in use, remove this exception.
