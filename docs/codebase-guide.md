# Aspirova codebase guide

*For engineers who need to find their way around the code. Read this before you change anything.*

The numbered docs (`01`–`08`) explain **why** Aspirova is built the way it is, and the decision log in
[`README.md`](README.md) records rulings that bind the code. This guide covers **where things are and how
they connect**: what each package owns, how a listing travels from a company's careers page to a
student's inbox, and how to make the common kinds of change safely.

If this guide and the code disagree, the code wins. Fix the guide in the same PR.

---

## 1. The system in one picture

```
                         ┌───────────────────────────── Cloudflare ─────────────────────────────┐
 Browser ──────────────► │ Worker "aspirova-web": Next.js 16 via OpenNext (frontend/)           │
                         │   ISR pages cached in R2 (aspirova-next-cache) + D1 tag cache        │
                         │   /_next/static/* served from Pages at static.aspirova.org           │
                         └──────────────┬───────────────────────────────────────────────────────┘
                                        │ HTTPS JSON (public reads + signed-in calls with a Supabase JWT)
                                        ▼
                         ┌──────────────────────────────┐        ┌──────────────────────────────┐
                         │ FastAPI on Render, Singapore │──────► │ Supabase (Mumbai)            │
                         │ (backend/api, one instance)  │ verify │  Auth (Google, GitHub, email)│
                         └──────────────┬───────────────┘ tokens │  Storage (resume PDFs)       │
                                        │ SQLAlchemy over TLS    └──────────────────────────────┘
                                        ▼
                         ┌──────────────────────────────┐
                         │ Postgres 17, DigitalOcean    │  tsvector + pg_trgm search, pgvector,
                         │ droplet "aspirova-db" (SGP1) │  email outbox, crawl state. PRODUCTION.
                         └──────────────▲───────────────┘
                                        │ same models, same DATABASE_URL secret
                         ┌──────────────┴───────────────┐        ┌──────────────────────────────┐
                         │ GitHub Actions cron jobs     │──────► │ Cloudflare Email Sending and │
                         │ crawl, liveness, digests,    │        │ Resend (§4.4), R2 (backups,  │
                         │ backups (backend/scripts)    │        │ logos), Telegram, Google     │
                         │                              │        │ Indexing API                 │
                         └──────────────────────────────┘        └──────────────────────────────┘
```

Two rules shape everything:

- **Read path and write path are separate.** The API on Render only reads listings and serves user
  actions. Crawling, ingestion, liveness checks and email sending run as GitHub Actions jobs. A
  crawler or browser-automation import in `api/` is a merge-blocking violation (Doc 08 §3).
- **Postgres is the only data plane.** Search, vectors, the email queue and crawl state all live in the
  one database. Upstash Redis is an optional second cache tier and rate-limit backend; everything
  works without it.

---

## 2. Repository map

| Path | What lives there |
|---|---|
| `backend/api/` | FastAPI routers, one module per URL area, plus middleware and response schemas |
| `backend/core/` | Domain code shared by every process: ORM models, config, DB engine, gating, email outbox, pure business rules |
| `backend/crawlers/` | One `SourceAdapter` per source type, and `runner.py`, the crawl entry point |
| `backend/pipeline/` | What happens to data after a fetch: ingest, dedup, expiry, liveness, enrichment, notifications |
| `backend/scripts/` | Command-line entry points run by GitHub Actions or by hand (see §6) |
| `backend/migrations/` | Alembic migrations. The schema contract: `core/models.py` mirrors them |
| `backend/data/` | Curated JSON: company boards, reviewed organiser events (`curated_events.json`, which says how to add one; `pipeline/ingest.py` never lets another source replace their text), programmes, hiring calendar, taxonomy, prestige lists, company logo overrides |
| `backend/tests/` | Pytest suite (about 8,100 tests). Runs against a throwaway pgvector Postgres |
| `frontend/app/` | Next.js App Router routes. One folder per URL |
| `frontend/components/` | React components. `components/ui/` holds the shadcn/Radix primitives |
| `frontend/lib/` | Typed API client (`api.ts`, `types.ts`), query-string helpers, formatting and pure logic |
| `smoke/` | Read-only production canaries and the accessibility audit (own uv environment) |
| `infra/db/` | Database droplet provisioning and the operations runbook |
| `docs/` | Canon (`01`–`08`), decision log, handoffs, audits, and this guide |
| `.github/workflows/` | CI plus every scheduled job (§6) |

---

## 3. Backend packages and their boundaries

Dependencies point downward only:

```
 entry points     api/ (HTTP)      crawlers/runner.py (crawl)      scripts/ (CLIs and jobs)
                      │                    │                              │
                      └────────────────────┼──────────────────────────────┘
                                           ▼
 pipeline/        ingest, dedup, expire, liveness, rescue, enrichment, notifications
                                           │
                                           ▼
 crawlers/        source adapters: fetch and parse one source each
                                           │
                                           ▼
 core/            models, settings, DB engine, seams, deterministic rules
```

| Package | Owns | Must not |
|---|---|---|
| `core` | Models, config, DB engine, `can()` gating, `ai_client`, email outbox and transport, deterministic rules (eligibility facts, pay formatting, freshness, taxonomy), text normalisation (`normalize.py`, `location_country.py`) and the shared listing query filters (`opportunity_filters.py`) | Import any other package |
| `crawlers` (adapters) | Fetching and parsing one source each; robots.txt; HTTP retry helpers; the adapter registry (`registry.py`) and crawl coverage records (`coverage.py`) | Write to the DB; be imported by `api` |
| `crawlers/runner.py` | Orchestrating a crawl: which boards, in what order, with what time budget | Hold parsing or ingest rules (those belong to adapters and `pipeline`) |
| `pipeline` | Turning fetched listings into canonical opportunities and keeping them true (ingest, dedup, expire, liveness, rescue, enrichment), and composing notifications | Import `api` or `scripts` |
| `api` | HTTP: routing, auth, request validation, response shaping, caching and rate limits | Crawl, call an AI SDK, or send mail directly |
| `scripts` | Thin CLIs: parse arguments, open a session, call `pipeline`/`core`, print a summary, set an exit code | Hold logic that another entry point needs |

**The direction is enforced.** `backend/tests/test_import_layers.py` fails CI when a module imports a
package above it, when `api` imports `crawlers`, or when anything but `scripts` imports
`crawlers/runner.py`. The only exception it allows is the runner itself importing `pipeline`. When the
test fails, move the shared code down to the lowest package that needs it (usually `core`) rather than
importing upwards.

The seams the canon depends on (Doc 08 §5) are deliberately narrow. Go through them, never around:

| Seam | File | Rule |
|---|---|---|
| Source adapters | `core/adapters.py` (`SourceAdapter`, `RawListing`, `NormalizedListing`) | A new source is a new adapter plus a `sources` row. The pipeline does not change |
| AI calls | `core/ai_client.py` | No provider SDK import anywhere else. Blank keys use a local stub. All AI is deferred by founder ruling |
| Plan gating | `core/gating.py` (`can(db, user, feature)`) | Never compare plan names in code |
| Email | `core/email_client.send_email` → `core/email_outbox.py` | Every send is a durable outbox row with a budgeted lease before any HTTP call |
| DB connections | `core/db.make_engine` | Every connection gets a 20-second limit per statement and a 2-minute limit on an idle open transaction. API requests share a pool of six (`api/deps.py`) |
| Razorpay | `core/razorpay_client.make_razorpay_client` | Every call has a time limit. `RazorpayNoAnswer` means the outcome is unknown, so never report success or failure |

---

## 4. How the main flows work

### 4.1 From a careers page to a listing (daily crawl)

`.github/workflows/crawl-tier1.yml` runs once a day at 01:19 UTC (06:49 IST). Its steps, in order:

1. **Prepare sources.** `scripts.relocate_boards`, `scripts.seed_companies --sources-only` and
   `scripts.discover_boards` make sure every board in `backend/data/company_boards.json` has a
   `companies` row and every adapter has a `sources` row.
2. **Crawl ATS boards** with `python -m crawlers.runner --tier 1 --group ats`. For each company with an
   `ats_type` (Greenhouse, Lever, Ashby, Workday and others, see `ATS_ADAPTERS` in `crawlers/registry.py`), the
   runner fetches the board concurrently, skips boards whose content fingerprint has not changed, and
   ingests the rest with a few parallel workers, one DB session per board.
3. **Crawl aggregators** with `--group aggregator`: Unstop, Devpost, Devfolio, RemoteOK, government
   notice boards and others (`AGGREGATOR_ADAPTERS`, same file). One fetch spans many companies, so each
   listing's company is resolved by name (`pipeline/company_resolution.py`). `preload_companies` in
   `pipeline/ingest.py` first reads the known companies of the next 25 listings together, only to save
   database round trips. Each source has its own time budget. Every fetch also records how much of the
   source it saw (`crawlers/coverage.py`); only a crawl marked `complete` there counts as evidence in
   step 4.
4. **Retire what disappeared** (`scripts.expire_missing` → `pipeline/expire.py`). A listing closes when
   its deadline passes or when a crawl that *could have seen it* did not. Only boards crawled in full
   and the sources in `FULL_INVENTORY_SOURCES` may retire on absence, and only when the crawl saw at
   least half of what was open. Breaking this rule once closed about 2,000 live jobs.
5. **Hide, prune and check liveness.** `compute_hidden`, `cleanup_expired_competitions`, then
   `check_listing_liveness` (`pipeline/liveness.py`), which visits apply pages within a time budget and
   closes a listing only on positive evidence. `rescue_closed_listings` re-opens recent false closures,
   but never from a Lever or Ashby page marked `noindex`: the company has unlisted that job.
   `pipeline/liveness.py` holds the HTTP side (per-host limits, the Workday checker, batching) and the
   loop; which listings to check and every write back to `opportunities` live in
   `pipeline/liveness_db.py`.
6. **Alert and report.** `notification_worker --instant-alerts` sends paid users' company alerts,
   `report_crawl_staleness` fails the run if a source has gone stale, and `crawl_retry` re-dispatches a
   hung or truncated crawl.

In `crawlers/runner.py`, `run_tier` is the outline of steps 2 and 3: `_load_work_list` picks the
boards and aggregators (stalest first), `_run_ats_phase` prefetches and ingests the ATS boards under the
ATS budget, and `_run_aggregator_phase` crawls one aggregator at a time, with
`_aggregator_source_budget` deciding each one's share of the group budget. One board is crawled by
`crawl_company_board`, one aggregator by `crawl_aggregator`. When the fetched listings are the same as
last time, `_confirm_unchanged_board` or `_confirm_unchanged_aggregator` marks them as seen and the crawl
ends there. The two stay separate because they may reopen different closed listings: a board any it sees
again, an aggregator only for the sources allowed to (`FULL_INVENTORY_SOURCES`, and the rolling feeds for
their own time-limit closures). Neither overrides a founder's withdrawal or a passed deadline.

In `pipeline/liveness.py`, `check_listing_liveness` is the outline of step 5's check: it selects
candidates, `_workday_sweeps` groups listings on the same Workday board into one list sweep, and
`_checked_batches` runs `_observe` on each candidate in worker threads. For each batch, `_apply_checks`
writes the evidence (only with `--apply`) and `_count_batch` adds it to the run's totals.
`_account_unfinished` records what the time budget or a rate limit left unchecked. A single apply page
is visited by `inspect_destination` in `pipeline/destination_check.py`. It follows a redirect only when
`_redirect_target` allows it (same site, same ATS board or the company's own board; never to a login
page, never from https to http) and classifies the final page in `_classify_page`.

Inside step 2 and 3, every listing goes through the same path:

```
adapter.fetch() ──► RawListing (exact payload + content_hash)
adapter.parse() ──► NormalizedListing (title, company, location, apply_url, dates, meta)
pipeline.ingest.ingest_one()
   ├─ clean text, sanitise dates, derive country
   ├─ identity fast path: (source, external_id) already linked → refresh that opportunity
   │     (_refresh_linked_opportunity)
   ├─ otherwise pipeline.dedup.find_matching_opportunity()  (pg_trgm on normalised title, same company)
   │     match → attach as another source of the same opportunity (_merge_into_existing)
   │     none  → create a new canonical Opportunity with a stable slug
   ├─ write provenance (opportunity_sources, raw_listings)
   └─ record changed slugs  ──►  pipeline/revalidate.py tells the frontend which ISR pages to refresh
```

ORM hooks in `core/models.py` recompute `eligibility_facts` and destination facts whenever the title,
description, location or apply link changes, so every write path keeps them current.

### 4.2 A public page view

```
Browser → Cloudflare Worker (Next.js page in frontend/app/…)
            server component calls frontend/lib/api.ts → fetchListing() with ISR (`revalidate`)
          → FastAPI middleware, outermost first:
              CORS → Timing (X-Total-Time-Ms, X-DB-Time-Ms) → PrivateCache → RateLimit → ReadCache
          → router in backend/api/<area>.py
              shared WHERE clauses from core/opportunity_filters.py (visibility, closed, stale, eligibility)
          → Postgres (indexed queries only; nothing heavy on this path)
```

`ReadCacheMiddleware` (`api/middleware.py`) serves repeat public GETs from the cache in `core/cache.py`:
in-process (L1), with Upstash as an optional second tier (L2). Page HTML is cached by Next.js ISR in R2. When the crawl changes a
listing, `pipeline/revalidate.py` posts its slug to `frontend/app/api/revalidate/route.ts`, which
invalidates only that page and the list pages that show it.

In `api/feed.py`, `get_feed` is the outline of the main listing query. `_feed_filters` builds the WHERE
clauses, `_source_rank` ranks each listing within its source so one source cannot fill a page, and
`_feed_ordering` builds the ORDER BY for the chosen sort, always ending in `id` so pages never overlap.
The home page takes a different path: when it asks for logos (`prefer_logos`) on the first page of the
student sort and `_has_filters` finds nothing narrowed, `landing_feed_rows` in `api/landing.py` picks
the rows, keeping only companies with a logo and mixing well-known ones with the rest.

### 4.3 A signed-in action

The browser signs in with Supabase (`frontend/lib/supabase/`, `lib/useSession.ts`) and sends
`Authorization: Bearer <access token>` on account calls. `api/auth.get_current_user` asks Supabase to
validate the token and loads or creates the matching `users` row. Any plan-dependent behaviour then
asks `core.gating.can(db, user, "<feature>")`, which reads limits from `plans.features`.

### 4.4 Email

```
scripts.notification_worker (cron) ─► one pipeline module per email composes it:
                                          notifications.py        daily digest + shared helpers
                                          hackathon_picks.py      the digest's hackathon picks
                                          company_alerts.py       followed-company alerts (HTML in
                                                                  company_alert_email.py)
                                          closing_soon_alerts.py  saved listings closing soon
                                          saved_search_alerts.py  saved-search matches
                                          weekly_report.py        the weekly report
                                   ─► core.email_client.send_email()
                                   ─► core/email_outbox.py: pick the sender, then commit an outbox
                                                            row and a budgeted lease
                                   ─► Cloudflare Email Sending or Resend, over HTTP

Resend ─► webhook ─► api/delivery.py (signature check) ──────────────┐
Cloudflare ─► queue ─► core/cloudflare_email_events.py (we pull it) ─┴─► core/email_events.py
```

Payment, waitlist, report and account emails go through the same outbox, straight from the API or a
script.

**Which sender.** Email is moving from Resend to Cloudflare one group at a time (decision log,
2026-12-23). `EMAIL_CLOUDFLARE_GROUPS` lists the groups that Cloudflare sends; blank means Resend sends
everything. `_provider_for` in `core/email_outbox.py` decides for each email, using the groups in
`core/email_policy.py`:

| Group | Emails |
|---|---|
| `account` | payment, waitlist, report and account emails |
| `alerts` | company, instant, closing-soon and saved-search alerts |
| `digest` | the daily digest and the weekly report, and only for a reader whose yes to that email is stored; the rest stay on Resend |

An email whose last attempt may have been accepted stays with the sender that made it. If Cloudflare's
settings are missing, its emails wait in the queue and never fall back to Resend. Supabase sends the
sign-up and password emails itself, outside this code.

**Daily limit.** Both senders share one limit per UTC day: 85 attempts unless `EMAIL_DAILY_BUDGET` says
otherwise. Digests and weekly reports leave the last 10 for other email (`EMAIL_DIGEST_RESERVE`), and
company, instant and saved-search alerts leave the last 3 (`EMAIL_ALERT_RESERVE`). An email over the
limit waits for the next UTC day. Each kind also has a maximum age (`POLICIES` in
`core/email_policy.py`): a digest is only good for its own day, so a reader who missed one gets the next
day's instead and is served first. Cloudflare has a daily limit of its own, which it reports with a 429.

**Bounces and complaints.** Resend calls our webhook. Cloudflare puts events on a queue
(`CLOUDFLARE_EMAIL_QUEUE_ID`), and every `notification_worker` run collects them before it sends.
From either sender, a hard bounce or a complaint stops all later email to that address
(`email_suppressions`).

Sent-notification rows are the dedup key, so a re-run never mails the same thing twice. Every bulk
email carries one-click unsubscribe headers (`core/unsubscribe.py`).

In `core/email_outbox.py`, `send` commits the outbox row and `drain` picks up queued ones later; both
call `attempt_delivery`, the outline of one attempt. `_settle_without_sending` ends it early if the email
is already accepted, finished, expired, leased, not due, cancelled or suppressed, and
`_recipient_withdrew` if the account or saved search is gone or the reader opted out. `_close_lost_attempt`
marks a crashed worker's attempt as unknown, and `_retire_if_exhausted` stops after too many attempts or
once a retry could send twice. Resend's idempotency key makes an early retry safe. Cloudflare has no such
key, so `_settle_cloudflare_uncertainty` never resends an alert or digest that may have been accepted, and
resends account mail at most once, after 15 minutes. Under a global advisory lock, `_reserve_budget`
takes one of the day's slots or defers to tomorrow. `_commit_lease` then commits the lease, slot and
attempt: nothing is sent before that commit. `_relock_leased` locks the row again and checks that nothing
changed, `_call_provider` submits the email once, and `_record_result` marks it sent, queued for retry,
failed or dead.

The sender modules import `send_email`, `wants` and `already_sent_today` from
`pipeline/notifications.py`. Tests replace those names on the module that sends, so a test of company
alerts patches `pipeline.company_alerts.send_email`, not the copy in `notifications`.

---

### 4.5 Listing validation and student relevance

`core/listing_quality.py` extracts versioned findings and description evidence into
`opportunities.listing_quality`. The role-rank trigger keeps `listing_conflict`, the plain
column every feed filters on. Ingest refreshes the result from canonical fields. Founder
decisions in `meta.listing_quality_overrides` survive source refreshes and can clear a finding or
confirm its evidence after the source text changes. Run `scripts.review_listings` to group current
findings by code. Add `--apply` to record a single `--clear SLUG` or `--confirm SLUG` decision with
`--code` and `--reason`.

Apply Alembic revision `a0f06d23c7e1` before deploying the readers or writers. From `backend/`,
run `uv run python -m scripts.backfill_role_rank --listing-quality --dry-run` and then
`uv run python -m scripts.backfill_role_rank --listing-quality --batch 500`. This refreshes stored
judgments, the trigger-maintained rank, and additive campus facts in short transactions. Direct
detail and bounded similar reads can check legacy rows before backfill. Catalogue filters treat
unprocessed rows as unknown until ingest or backfill supplies evidence.

`core/opportunity_filters.py` excludes conflicts from recommendations and outbound picks. Explicit
search and direct listing pages retain them under the existing search and safety rules. Grad year,
study level, degree, campus and work authorization filters keep unstated facts by default.
`GET /opportunity/{slug}/similar` uses two database queries at most. The second combines up to
four indexed pools capped at 32 IDs apiece, so the ranker receives at most 128 candidates. Domain
or meaningful skill overlap is required. Same-market broader matches carry `similar_fallback`.

---

## 5. Data model cheat sheet

All tables are defined in `backend/core/models.py` and created by `backend/migrations/versions/`.

| Group | Tables | Notes |
|---|---|---|
| Catalogue | `opportunities`, `companies`, `sources`, `opportunity_sources`, `raw_listings`, `tags`, `opportunity_tags` | One canonical `opportunities` row per real-world opening; `opportunity_sources` records every source that listed it; `meta` (JSONB) carries source-specific facts |
| Career calendar | `preparation_items`, `calendar_feeds` | A reader's own checklist state and the hash of their private calendar link. `core/career_calendar.py` feeds the page, the link and the reminders. Official requirements live in `data/programme_requirements.json`, each with its quote, source and review date |
| Programmes | `programmes`, `programme_editions`, `programme_watches` | Curated recurring programmes. No code path may set an edition to `open`; only a human can |
| Users | `users`, `bookmarks`, `saved_searches`, `dream_companies`, `resume_profiles`, `notifications` | `users.id` is the Supabase Auth user id |
| Billing | `plans`, `subscriptions`, `subscription_upgrades` | Feature limits live in `plans.features` and are read only through `can()` |
| Email | `email_outbox`, `email_attempts`, `email_suppressions`, `email_budget_days`, `email_webhook_events` | The durable queue behind every send |
| Operations | `crawl_runs`, `source_state`, `ai_usage`, `bug_reports`, `google_indexing_notifications`, `telegram_posts`, `opportunity_view_counts`, `opportunity_action_counts`, `crawl_jobs` (unused) | Counters and audit trails for cost-bearing work |

---

## 6. Scheduled jobs

Every job runs from `backend/` with `uv run python -m <module>` against the production database.

| Workflow | When (UTC) | Runs |
|---|---|---|
| `crawl-tier1.yml` | daily 01:19 | The full crawl sequence in §4.1 |
| `logos.yml` | after each crawl | `scripts.logo_worker`: find and store company logos in R2. Wikidata's logos come straight from `upload.wikimedia.org`, because Commons' robots.txt closes its `/wiki/Special:` pages |
| `notifications-digest.yml` | 04:47, 06:13, 08:41, 10:23 | Company alerts, the daily digest, closing-soon and saved-search alerts |
| `weekly-report.yml` | Monday 08:00 | `verify_programmes`, then the weekly career report |
| `calendar-refresh.yml` | daily 03:23 | `scripts.refresh_calendar`: re-read official hiring-calendar pages |
| `telegram.yml` | daily 03:37 | `scripts.post_telegram` (dry run unless `TELEGRAM_ENABLED`) |
| `google-indexing.yml` | daily 12:23 | `scripts.notify_google_indexing` |
| `backup.yml` | daily 19:17 | `scripts.backup_db` to R2, plus the Supabase Auth backup |
| `restore-drill.yml` | 1st of month 04:00 | `scripts.restore_drill`: restore last night's backup and check it |
| `prod-smoke.yml` | every 6 hours | `smoke/` canaries against the live site |
| `a11y-audit.yml` | Monday 03:30 | Accessibility audit of public pages |
| `enrich.yml`, `probe-sources.yml` | manual only | AI enrichment (deferred) and government-source probes |
| `deploy-cloudflare.yml` | push to `master` touching `frontend/` | Build and deploy the Worker |
| `ci.yml` | every push and PR | ruff, black, migrations, pytest; eslint, tsc, Next build; Worker bundle check |

`backend/scripts/` also holds tools nothing schedules: `backfill_*` one-off data migrations, `seed_*`
loaders, evaluation scripts (`*_eval.py`, `search_benchmark.py`) and founder operations
(`flag_listing.py`, `restore_from_backup.py`). Each script's docstring says when to run it.

---

## 7. Frontend structure

- **Routes** (`frontend/app/`). Public list pages (`/`, `/internships`, `/jobs`, `/remote`,
  `/competitions`, `/scholarships`, `/research`, `/companies`, `/programmes`, `/calendar`) and detail pages
  (`/opportunity/[slug]`, `/companies/[slug]`, `/programme/[slug]`) render on the server and are cached
  with ISR. Signed-in areas (`/account`, `/saved`, `/notifications`, `/resume`, `/copilot`) load their
  data in client components after sign-in. `app/api/revalidate/route.ts` receives cache invalidations
  from the crawler; `app/sitemap-index.xml/route.ts` and the `opengraph-image.tsx` files are the other
  non-page routes.
- **Data** (`frontend/lib/`). `api.ts` holds every backend call and `types.ts` every response shape, so a
  backend schema change has exactly one place to land. Server-side list fetches go through
  `listingFetch.ts`, which validates the payload and tags it for revalidation. Query-string parsing for
  each listing page lives beside it (`feedQuery.ts`, `opportunityListingQuery.ts`, `programmesQuery.ts`).
  What a listing page says about its status, dates and Apply button is worked out in `listingStatus.ts`, and
  its event details in `competition.ts`; `app/opportunity/[slug]/page.tsx` only renders them.
- **Components** (`frontend/components/`). Feature components are flat in this folder, except for the
  groups `account/`, `calendar/`, `onboarding/` and `resume/`. `ui/` holds generated shadcn primitives
  (do not hand-edit them beyond styling). The logic of the larger features is in hooks:
  - `account/useAccountDeletion.ts`: deleting an account, including resuming after a fresh sign-in.
  - `resume/useResumeAccount.ts`: skills, exposure and the saved resume's details.
  - `resume/useResumeFile.ts`: the resume text and the PDF.
  - `resume/useResumeMatches.ts`: the match finder, behind `AI_FEATURES_ENABLED` (`lib/aiFeatures.ts`),
    which is off.

  Such a hook sits in the feature's folder beside the components that use it, and those components only
  render.
- **Shared data with the backend.** `lib/taxonomy.json` is copied byte for byte into the backend, and CI
  fails if the two differ (`scripts/taxonomy-parity.mjs`, `core/taxonomy.py`).
- **Prerendered pages must build with the backend down.** Every server fetch has a fallback
  (`lib/buildFallback.ts`), because CI builds without an API.

---

## 8. How to make common changes

**Before writing a helper, look here first.** Each of these replaced several private copies:

| Need | Use |
|---|---|
| Coerce a payload value to text, parse an ISO or epoch date, hash a payload, HTML to text, HTTP with retries | `crawlers/common.py` (`as_text`, `parse_iso_datetime`, `parse_epoch_or_iso_datetime`, `iso_or_none`, `content_hash`, `extract_text`, `request_with_retries`) |
| Slugs, normalised titles and company names, category from a title | `core/normalize.py` (`slugify`, `normalize_title`, `normalize_company_name`, `company_key`, `classify_category`) |
| Make a datetime UTC (a naive value is taken as UTC already) | `core/timeutil.as_utc` |
| Read or set who wrote a listing's summary (`meta.summary_source`) | `core/summarise.py` (`summary_source`, `meta_with_summary_source`, `meta_without_summary_source`) |
| An argparse option that must be a positive whole number | `scripts/cli.positive_int` |

**Add a crawl source**
1. Write `backend/crawlers/<name>.py` with a class implementing `SourceAdapter` (`fetch`, `parse`,
   `health`). Use `crawlers/common.py` for the user agent, retries, hashing, HTML-to-text and value
   parsing (`as_text`, `parse_iso_datetime`, `parse_epoch_or_iso_datetime`).
   Keep `requires_browser = False` unless no JSON or XHR endpoint exists.
2. Register it in `ATS_ADAPTERS` (one board per company) or `AGGREGATOR_ADAPTERS` (one feed, many
   companies) in `crawlers/registry.py`. Give an aggregator a time reserve in
   `AGGREGATOR_SOURCE_RESERVE_SECONDS` (`crawlers/runner.py`). Every adapter also needs a freshness
   cadence in `SOURCE_CADENCE` (`core/freshness.py`); a test checks that.
3. Add a captured real payload under `backend/tests/fixtures/` and a parse test.
4. Do **not** add it to `FULL_INVENTORY_SOURCES` unless one crawl returns every open listing.

**Add an API endpoint**
1. Add the route to the matching `backend/api/<area>.py` router (or a new router included in
   `api/main.py`), with request and response models in `api/schemas.py`.
2. Use `Depends(get_db)` for a session and `Depends(get_current_user)` for anything personal; check plan
   limits with `can()`.
3. Reuse the query helpers in `core/opportunity_filters.py` so the endpoint hides closed, stale and unsafe listings
   the same way every other endpoint does.
4. Add the response type to `frontend/lib/types.ts` and the call to `frontend/lib/api.ts`.

**Change the schema**
1. `cd backend && uv run alembic revision -m "<what>"`, write `upgrade()` and `downgrade()`, and update
   `core/models.py` to match. Prefer nullable columns and avoid full-table rewrites: the production
   table holds tens of thousands of rows.
2. Test it on the local pgvector container. The founder runs production migrations.

**Gate a feature by plan**: add the key to the plan rows in `scripts/seed_plans.py` (the canonical
`plans.features` seed) and call
`can(db, user, "<key>")`. Never write `if plan == "pro"`.

**Add a scheduled job**: put the logic in `pipeline/` or `core/`, add a thin `scripts/<job>.py` CLI with
a docstring, and add a workflow under `.github/workflows/` that runs it with `uv run python -m`.

---

## 9. Running and testing locally

**Never point tests, scripts or a local API at the production database.** Use a throwaway container:

```bash
docker run -d --name aspirova-pg -p 5432:5432 \
  -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=aspirova_test \
  pgvector/pgvector:pg16
cd backend
export DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/aspirova_test
uv sync
uv run alembic upgrade head
uv run python -m scripts.seed_plans && uv run python -m scripts.seed_ci   # what CI seeds
uv run pytest            # about 2–3 minutes
uv run ruff check . && uv run black --check .
```

Frontend:

```bash
cd frontend && pnpm install
pnpm lint && npx tsc --noEmit
pnpm test       # unit tests (node --test over every *.test.mjs); CI runs the same command
pnpm build      # needs NEXT_PUBLIC_API_URL; builds with the backend down
```

A green gate is necessary but not enough (decision log, 2026-08-17): exercise a change against real data
or a rendered page and put the numbers in the PR.

---

## 10. Rules the code must keep

These come from the decision log and are easy to break by accident. Each has tests; if one fails, the
test is right.

- **Absence is evidence only when the crawl could have seen the listing** (`pipeline/expire.py`,
  `pipeline/crawl_safety.py`).
- **A programme is never shown as open unless a human verified that edition.** No code may infer it from
  a date.
- **All AI is deferred.** Deterministic code only; anything that writes `summary` records
  `meta.summary_source` so a later AI upgrade can tell what it may overwrite.
- **The primary source owns canonical fields.** A secondary source that lists the same opening adds
  provenance; it does not overwrite what the primary source says.
- **Pay is shown only when the listing states it** (`core/pay_format.py`).
- **Reading is public, applying needs sign-in.**
- **Every outbound email is budgeted and deduplicated, and every bulk email is unsubscribable.**

---

## 11. Code conventions

- **Formatting and lint**: black and ruff (line length 100) for Python; eslint and strict TypeScript for
  the frontend. CI enforces all four.
- **Names say what a thing is**: adapters end in `Adapter`; one adapter per source *type*, parameterised
  by board, never one per company.
- **Every module starts with a docstring** that says what it is for and what it must never do. Public
  functions with non-obvious behaviour get a docstring too.
- **Comments explain why the code is the way it is now.** Put the history (which incident, which PR)
  in the commit message and PR, not in the code. Audit codes such as `ALERT-07` are fine as a pointer,
  but the sentence around them must make sense without the audit open.
- **Constants over magic numbers**, named at module top with a one-line reason.
- **Fail soft at the edge, loud in the logs.** A broken source degrades that source only; never
  `except: pass`.
- **Idempotent pipeline stages.** Re-running a crawl, backfill or worker must not duplicate rows or
  emails.

---

## 12. Glossary

| Term | Meaning |
|---|---|
| Canonical opportunity | The one `opportunities` row for a real-world opening, however many sources list it |
| Raw listing | The exact payload one source returned for one posting (`raw_listings`) |
| Board | One company's careers page on one ATS (`companies.ats_type` + `ats_board_id`) |
| ATS source / aggregator | A per-company applicant-tracking board vs a feed spanning many companies |
| Full-inventory source | A source whose single crawl returns every open listing, so absence means closed |
| Liveness check | Visiting a listing's apply page to confirm it is still open (`pipeline/liveness.py`) |
| Rescue | Re-checking recent closures and re-opening false ones |
| Freshness | How recently a listing was verified, shown to readers (`core/freshness.py`) |
| Digest | The daily email of new listings matching a reader's profile |
| Company alert | An email when a followed company posts a new listing |
| Programme edition | One year's run of a recurring programme (for example GSoC 2027) |
| ISR | Next.js incremental static regeneration: cached page HTML refreshed on a timer or on demand |
| L1 / L2 cache | In-process API read cache / optional Upstash tier (`core/cache.py`) |
