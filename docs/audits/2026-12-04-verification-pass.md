# Verification pass — Final Fixes and Release Checklist (2026-12-04)

Read-only pass over the checklist's verify-type and recommendation tickets, run after PRs #241–#247 merged and the
posting-date migrations and backfill were applied. All numbers below come from production on 2026-12-04 (public API
`aspirova-api.onrender.com`, site `www.aspirova.org`, release `ad01068`, crawl run 47248174574). Nothing was written
to production; no account was created; no test ran against the database.

**Legend.** **Verified**: the "Done when" criterion was exercised and holds. **Partly verified**: the measurable part
holds; the rest needs labelling, staging or an account. **Failed**: a criterion does not hold; the fix is listed.
**Founder action**: blocked on a setting only the founder can change. **Not run**: needs staging, a sandbox or real
users. **Feature work**: a recommendation, not a defect; not built in this pass.

## Summary

| Ticket | Result | One-line evidence |
| --- | --- | --- |
| TRUST-14 pay and geography | **Failed** | "$912,000 – $1,254,000 MXN" stored as USD; it is the #1 "Highest paid" result |
| DISC-14 unified search | **Failed** | Default sort: "hackathon" puts 0 of 166 matching hackathons in the top 20 |
| TRUST-10 link precision | **Failed** (94.7% vs ≥98%) | 100-link sample, 17 sources: 71 alive, 4 dead but open, 25 inconclusive |
| ALERT-12 delivery proof | **Founder action** | `DELIVERY_ADMIN_TOKEN` and `RESEND_WEBHOOK_SECRET` are not set on Render |
| SAFE-13 accessibility | **Not run locally**; audit workflow queued | Headless Chromium is blocked on this machine; the site denies framing |
| REL-05 company pages | **Verified** | Page 1 → 308 `/companies`; page 2 → 200 with its own canonical; page 47 → 404 |
| TRUST-11 reconciliation | **Verified** | Absence breaker blocked 4 sources and 25 boards; zero-fetch boards are `partial` |
| TRUST-16 dedup | **Verified** on sample | 2,068 live roles: 0 duplicate clusters, 0 shared destinations |
| TRUST-17 report privacy | **Verified** | Public status is an explicit allowlist; an unknown reference → 404 |
| CAL-15 calendar counts | **Verified** | 169 registry rows = 169 published (143 dated + 26 rolling), 0 unexplained |
| DISC-15 eligibility | **Partly verified** | Default filters keep unknowns (99.7%); strict mode narrows to stated facts |
| DISC-16 career stages | **Partly verified** | "All career stages" shows all 55,582 roles; 100-example labelling not done |
| WORK-08 tracking | **Partly verified** | Clicking Apply never sets "applied"; the user confirms in a prompt |
| CAL-14, ALERT-13, SAFE-08, WORK-11, REL-06 | **Not run** | Need staging fixtures, fault injection or authenticated test accounts |
| BILL-08 | **Not run** | Needs the Razorpay sandbox; no live charge is allowed |
| DISC-17, DISC-18, TRUST-15, CAL-16, CAL-17, CAL-18, WORK-10, BILL-10 | **Feature work** | Recommendations; not built |

## Failed

### TRUST-14 — foreign dollar currencies stored as USD
- Sample: 880 live roles (top 300 each of the pay, recent and student sorts); 368 carry compensation.
- Holds: no year-like or ID-like pay; no min > max; a paid internship without an amount stays `{paid: true}` and
  explicit unpaid stays `{unpaid: true}` (7 such rows inspected), so "undisclosed" is never "unpaid".
- Fails: `contentful-customer-success-manager-e6d3b07a` (Mexico City) reads "The typical base salary range for this
  position is $912,000 - $1,254,000 MXN annually" and is stored as USD 912,000–1,254,000 a year. It is the first result
  of the "Highest paid" sort.
- Cause: `backend/pipeline/role_signals.py` knows only INR, USD, CAD, AUD, SGD, GBP and EUR; the amount match stops
  before "MXN" and the bare `$` falls back to USD.
- Fix: skip amounts with an unsupported ISO code or a prefixed dollar symbol (MX$, NZ$, HK$, R$…), and add a dry-run
  backfill if stored rows do not self-correct on the next crawl. Queued as Codex task G, part 1.

### DISC-14 — weak matches outrank strong ones on the default search sort
The home and category search send `sort=student` by default (`frontend/lib/sortParams.ts`). `_search_ordering()`
orders it closed → student rank → relevance, so any internship that mentions the word beats every strong match of
another category.

| Query | Total | Top results | Strong matches available |
| --- | --- | --- | --- |
| hackathon | 492 | top 20 all internships | 166 hackathon/competition listings |
| scholarship | 64 | top 20 all internships | 13 programmes in the related strip |
| smart india hackathon | 24 | #1 "Sales and Business Development Intern" | 23 hackathons |
| google, microsoft, amazon, goldman sachs | 172–4,594 | 4–5 of the top 5 from the company | related strip shows the company |
| gogle (typo) | 0 | none | no typo tolerance (DISC-17 territory) |

Fix: rank by match strength (every term in title or company, or the query names the listing's category) before
student rank, only on the default sort when there is a query. Queued as Codex task G, part 2.

### TRUST-10 — link precision 94.7% against a 98% target
- Sample: 100 open listings stratified across 17 sources, each apply URL fetched once on 2026-12-04 with a browser
  user agent.
- Results: 68 alive; 3 Unstop single-page apps that render no title server-side (counted alive); 4 dead; 25
  inconclusive (13 × HTTP 403 and 12 bot challenges from Himalayas, Devpost, Jobicy and Workable, so not evidence
  either way).
- Precision on conclusive links is 71 / 75 = 94.7%.

| Dead listing | Source | Last seen | Origin today |
| --- | --- | --- | --- |
| decathlontechnology junior ops engineer apprenticeship | arbeitnow | 2026-12-01 | HTTP 410 |
| rush-street-interactive product marketing internship | jobicy | 2026-11-18 | HTTP 410 |
| docusign product manager intern | github_lists | 2026-12-04 | "no longer available" on careers.docusign.com |
| aurora-innovation staff program manager | ashby | 2026-12-03 | HTTP 404 |

- Accounting gap in the same crawl: `LIVENESS SOURCE jobicy: scanned=5 alive=0 closed=0 inconclusive=0`. Five scanned
  rows got a verdict that is counted nowhere.
- "Blocked or inconclusive never shown as verified" holds:
  - The "Verified N days ago" label comes from `last_verified_at`, which the crawl stamps when it sees the row on the
    source.
  - `destination_facts.employer_verified` describes the destination's origin, not liveness.
  - The destination check itself is `unchecked` on 98% of a 2,068-row sample (2,032 rows).
- Fix: account for every scanned row, and close on a first HTTP 404/410 from the listing's own URL if Jobicy
  misclassifies it. Queued as Codex task G, part 3.
- Recommendation (not built): sources that are not full inventory (Jobicy, Arbeitnow, RemoteOK, GitHub lists) keep a
  listing up to 30 days after it leaves the feed. Re-check those by age of `last_seen_at` first.

## Founder action

### ALERT-12 — delivery health and Resend webhook are not configured
- Both admin endpoints fail closed with no data:
  - `GET /admin/delivery` (with or without a token) returns `503 Delivery admin is not configured`.
  - `/admin/delivery/view` returns the same.
- `POST /email/webhook` returns `503 Resend webhook secret is not configured`.
- Until both are set:
  - accepted mail cannot be told apart from delivered mail;
  - bounces and suppressions do not flow back;
  - the outbox health page has nothing to show.
- By code, the health output is aggregate only (status, kind, count; no recipients).
- Founder steps:
  1. Set `DELIVERY_ADMIN_TOKEN` and `RESEND_WEBHOOK_SECRET` on Render.
  2. Create the Resend webhook pointing at `/email/webhook`.

## Not run locally

### SAFE-13 — accessibility and mobile
- No public-page axe or viewport numbers yet.
- Windows Application Control blocks every local Chromium build on this machine ("Permission denied").
- The site sends `X-Frame-Options: DENY` and `frame-ancestors 'none'`, so pages cannot be framed at fixed widths.
- Existing coverage: the post-deploy smoke checks horizontal overflow on the home page only.
- Next: a report-only GitHub Actions audit is queued as Codex task G, part 4:
  - axe (WCAG 2.2 AA tags) on 14 public pages at 320, 390, 768 and 1440 px, plus 640 px as 200% zoom;
  - overflow, targets under 24 px, reduced motion and keyboard focus.
- Its first run supplies the scores this ticket asks for.

## Verified

### REL-05 — company directory pagination
- `/companies/page/1` → 308 to `/companies`.
- `/companies/page/2` → 200, canonical `/companies/page/2`, 120 company links.
- `/companies/page/46` → 200 with 68 links (5,468 companies).
- `/companies/page/47` → 404.
- `/companies/page/abc` → 307 to `/companies`.
- `/companies?page=N` is ignored and canonicalises to `/companies`.
- The Cloudflare $7 billing alert and the rate-limit rule were set on 2026-12-02 and 2026-12-04.

### TRUST-11 — no mass retirement from incomplete snapshots
Crawl run 47248174574 printed:
- `ABSENCE BREAKER: scopes=676 blocked_sources=4 blocked_boards=25`.
- Every board that fetched 0 listings is reported `partial`, not `success`, so absence on those boards cannot retire
  anything.
- `dead boards checked=15 closed=371` comes from boards that are gone at the origin: direct evidence, not absence.
- Workday liveness: 233 scanned, 230 alive, 3 inconclusive (429s), 0 wrongly closed.

### TRUST-16 — dedup and tenant identity
- 2,068 live roles from 21 pages of the recent, student and deadline sorts.
- 0 clusters with the same company, normalised title and location.
- 0 rows sharing one destination `url_key`.
- Workday tenant-scoped ids (#228) were verified on 2026-11-26: 854 boards, 854 groups.

### TRUST-17 — report lifecycle privacy
- `GET /reports/status/{reference}` serialises an explicit allowlist: reference, category, status, timestamps,
  resolution, founder note, listing slug and title.
- It never returns the message, contact email or user id.
- An unknown reference returns 404, and the endpoint is rate limited.
- Triage owner and response time are process, not code: the founder decides.

### CAL-15 — calendar reconciliation
- `/calendar/coverage`: 169 source rows, 169 metadata rows, 169 active.
- Published: 143 dated and 26 rolling. 0 rows without metadata, 0 skipped, 0 pending, 0 unexplained.
- Count unit: the coverage figure counts programmes. `/calendar` returns dated **items**, which can include more than
  one date per programme, so a window of 4 Dec 2026 – 3 Dec 2027 shows 162 items.
- The calendar page should say "programmes" when it shows the coverage total.

## Partly verified

### DISC-15 — eligibility hard facts

| Filter | Roles | Share of 55,582 |
| --- | --- | --- |
| `grad_year=2027` | 55,418 | 99.7% |
| `grad_year=2027` + stated only | 373 | 0.7% |
| `stage=undergraduate` | 53,006 | 95.4% |
| `stage=undergraduate` + stated only | 2,274 | 4.1% |
| `visa=needs&country=IN` | 49,931 | 89.8% |

- Unknown values are never excluded unless the user chooses "stated only".
- Precision comes from the DISC-04/DISC-06 held-out validation: grad years 1.00, stage 0.96, remote regions 0.92,
  work authorisation 1.00. The fresh 150-role labelling was not repeated.

### DISC-16 — career stages
- `experience=early` keeps 30,008 roles; `new_grad` keeps 2,043.
- Turning "for students" off (`students=false`) shows all 55,582, so the all-stages toggle exists.
- The 100 labelled examples (campus-only, graduate programmes, mixed seniority) need human labelling.

### WORK-08 — application tracking
- `frontend/components/ApplyLink.tsx` opens the source and only marks a role applied when the user confirms in the
  return prompt (`confirmApplied` → `markApplied`).
- WORK-09 (#242) keeps pending prompts per account, at most 20, for 24 hours.
- Status transitions, notes and archive history need a signed-in test account.

## Not run (staging, sandbox or accounts)

| Ticket | What it needs |
| --- | --- |
| CAL-14 | Watch → alert fixtures |
| ALERT-13 | Cross-channel dedup fixtures |
| SAFE-08 | Deletion lifecycle |
| WORK-11 | Storage fault injection |
| REL-06 | Authenticated journeys |
| BILL-08 | Razorpay sandbox |

All of these would email, charge or create real accounts if run against production. They wait for a staging stack or
test accounts the founder approves.

## Feature work (recommendations, not built)

| Ticket | Recommendation |
| --- | --- |
| DISC-17 | Search benchmark in CI; start it with the golden queries above and the "gogle" typo |
| DISC-18 | Navigation study with five unaided student testers |
| TRUST-15 | Source registry with a published coverage denominator; `/calendar/coverage` already does this for programmes |
| CAL-16 | Calendar eligibility evidence |
| CAL-17 | Programme → edition → listing linkage |
| CAL-18 | Revocable ICS feed |
| WORK-10 | Task and reminder workspace |
| BILL-10 | Contribution-margin dashboard |

## Method
- The scripts used plain HTTP GETs against the public API and site, plus one fetch of each of 100 third-party apply
  URLs.
- The crawl log came from `gh run view --log`.
- No credentials, cookies or production database connections were used.
