# Fourth regression audit (2026-12-10): verification pass

This pass covers the items the audit marked "Implemented / verify" or "methodology" that PRs #253–#257 did not cover. The evidence comes from the live public site and API, GitHub Actions logs and the code. No scripts or tests were run against the production database. User data and user counts are not recorded here.

## Summary

| Item | Result | Where |
|---|---|---|
| N-09 exact cutoffs and official timezones | Programmes **verified**; Devpost cutoffs **fixed** | PR #260 |
| N-10 watch-to-alert and date changes under failure | **Verified** | CI run 48555394594 |
| N-13 coverage labels describe real denominators | **Fixed** | PR #261 |
| N-14 apply URL precision and false closure | No false closure **verified**; dead links after an ATS move **fixed** | PR #262 |
| N-15 follow-up: two suspicious pay rows | **Fixed** (parser misread both) | PR #259, founder backfill |
| N-16 employer identity and dedup across sources | **Verified**, 0.2% residual gap noted; relocation defect fixed | PR #262 |
| N-19 public cache invalidation vs private data | **Verified** | – |
| N-21 eligibility and all-stage relevance | **Verified** | – |
| N-29 Pro value cannot rely on delayed mail | Write-up only; **founder-owned** | below |

## N-09: exact cutoffs and official timezones

- **Programme calendar (verified).**
  - Live `/programmes` has 169 programmes. Precision: month 105, unknown 26, day 20, none 18, minute 0.
  - Day-precision rows close at the end of the official local day. CERN closes at 22:59:59Z (Europe/Zurich). Imagine Cup closes at 2027-03-01T05:59:59Z (America/Chicago).
  - Rendered pages show "28 Feb 2027 (official, CST)" and "15 Apr 2027 (official, JST)".
  - In the ICS export, day precision becomes an all-day event with "Check the official cutoff time". Month and unknown precision become a tentative reminder. Tests cover PDT/PST/UTC/AoE/CET/BST and DST.
- **Devpost (defect, PR #260).**
  - The stated day was stored as 00:00Z. Against each hackathon's own page cutoff, 39 rows closed 5.0–28.8 h early (median 20 h).
  - Same-month ranges such as "Dec 10 - 18, 2026" did not parse, so 25 of 64 open hackathons had no deadline. The live feed showed 19 of 53 Devpost rows with a null deadline.
  - The adapter now reads the page's exact ISO cutoff. It is robots-checked and rate-limited at 1 request per second. If the page has no usable cutoff, the adapter falls back to 23:59:59 America/New_York on the stated day.
  - Live run: 64/64 exact, health ok, 165 s.

## N-10: watch-to-alert and date changes under failure (verified)

Master CI run 48555394594 (f3b809a) passed 7,199 tests, including:
- programme watch changes (198)
- watch digest (18)
- watch API (16)
- watch migration (3)

The covered behaviours:
- A failed digest retries without sending duplicates.
- Opt-out and unwatch cancel pending email.
- A withdrawn window keeps its in-app history.
- Tentative date shifts are quiet.
- Expired or superseded notices release their reservation (`test_email_budget.py::test_saved_notice_defers_email_but_keeps_in_app_and_pending`).

## N-13: coverage labels (fixed, PR #261)

The Dec 9 crawl (run 48305617049) had two labels that overstated or misstated coverage:

| Source | Before | After |
|---|---|---|
| isro | `isro 0/198 (0%)` | `isro 0 kept of 198 board notices (complete; skipped 198 closed, 0 not student roles, 0 duplicates)` |
| remoteok | `remoteok 100 (full-list, 1/1 boards complete)` | `remoteok 100 kept from 100/100 raw window (window complete)` |

All other labels were already truthful:
- ATS boards
- Workday partial
- Per-query totals flagged as invalid denominators
- Arbeitnow `?`
- Himalayas window plus catalogue total
- Devpost and SmartRecruiters declared totals

Closure is unchanged, because RemoteOK was never a full-inventory source. A public source registry and a missed-opportunity intake (N-13/N-30) remain product work.

## N-14: apply URL precision and false closure

- **Sample.** 237 active listings, up to 14 per source across all 18 sources in the feed, checked with production `fetch_destination_observation`:

| Outcome | Count | Detail |
|---|---|---|
| alive | 179 | |
| inconclusive | 53 | 403 bot walls 19 (himalayas 14, greenhouse/rubrik 2, github_lists 2, workday 1); timeouts 19 (jobicy 10, remoteok 7, arbeitnow 2); Workable 301 redirects 14; one off-site 307 |
| gone (404) | 5 | all `jobs.lever.co/sophos` |

- **No false closure.** `observation_liveness` maps only `gone` to closed. 403, timeout and redirect outcomes stay inconclusive and never close a listing.
- **Defect (PR #262).**
  - Sophos was moved from Lever to Ashby. Its Ashby postings dedup onto the old Lever rows (same company, title and location), so they stay fresh, but the apply link was only ever upgraded away from aggregators.
  - **41 of Sophos's 93 active rows sent applicants to a 404.** The other six relocated companies (freshworks, ledger, temporal, clickhouse, amplitude, webflow; 539 rows) have none.
  - Now the company's single current board replaces a former direct board's link. The rows correct themselves on the next Sophos board change, with no backfill.
- **Coverage gap, not a false closure.** Workable apply URLs always 301, so liveness can never confirm a Workable listing (14/14 inconclusive). This is worth a follow-up.

## N-15 follow-up: pay rows (fixed, PR #259)

- **RemoteOK `kyra-paid-media-manager-us-d8e7c4e0`** ($500k/yr). The text "managing paid media budgets of $500k+" names a marketing budget, not pay. The job page's own baseSalary is 80,000–162,000 USD. The parser now ignores "paid media/social/ads…" and "budgets" amounts.
- **Arbeitnow `wehrtyou-data-scientist-intern-2027-619a2b79`** ($5,800 USD/week, London). The source lists "New York: 5,800 USD / London: 4,350 GBP" weekly. When a posting lists several office bands, the parser now prefers the listing country's currency.
- **Measured** on the 584 top-paid production rows: 3 change (Kyra plus two Wehrtyou London rows) and 581 are unchanged.
- **Founder action after merge:** run `uv run python -m scripts.backfill_role_signals` (dry run), then `--apply`.

## N-16: employer identity and dedup across sources (verified)

- **Sample.** 2,785 active jobs and internships from the live feed.
- **Identity.** No company name is split across two company slugs.
- **Exact duplicates.** There are 0 company + title + location duplicates. 82 company + title groups have more than one row; 76 of them are same-source per-city postings, which are legitimate separate roles.
- **Residual gap (6 pairs, 0.2%).** An aggregator row with a country-level location next to the direct row with a city does not merge, for example Pinterest "United States" (Himalayas) vs "San Francisco, CA, US; Remote, US" (Greenhouse). Loosening location matching risks merging distinct multi-city roles, so this is left as a follow-up.
- **Cross-source ATS move.** See N-14 (PR #262).

## N-19: public cache vs private data (verified)

- **API.** Every private route returns `Cache-Control: private, no-store` with `cf-cache-status: DYNAMIC`, including unauthenticated 401/404/405 responses: `/bookmarks`, `/notifications`, `/home/desk`, `/saved-searches`, `/calendar/watches`, `/account`, `/resume` and `/referral`. A request with any `Authorization` header to a public route (`/feed`) returns `private, no-store` and `Vary: Authorization`. Anonymous `/feed` is public (`max-age=120, s-maxage=900`), with an in-process `x-cache` MISS→HIT.
- **Web.** `/saved`, `/notifications` and `/account` return `private, no-cache, no-store, max-age=0, must-revalidate`. Public pages carry `s-maxage`.
- **Invalidation.** A Stripe listing closed by absence at 2026-12-09T15:39Z is served from the page cache (`x-nextjs-cache: HIT`) showing "Applications closed" plus the verified careers fallback, so the crawl's revalidation reached it.

## N-21: eligibility and all-stage relevance (verified)

Live API, the first 500 rows of each query:

| Query | internship | job |
|---|---|---|
| no filter (total) | 10,328 | 46,546 |
| `grad_year=2027` (total) | 10,217 | 46,489 |
| sampled rows that state a year | 12 | 7 |
| sampled rows whose stated years exclude 2027 | **0** | **0** |
| `grad_year=2027&eligibility_stated=true` | 235, all state 2027 | 98, all state 2027 |
| `stage=undergraduate` sampled rows contradicting | **0** | **0** |
| `grad_year+stage+remote` non-remote leaks | 0 of 100 | 0 of 100 |

- Unknown eligibility stays visible by default, explicit contradictions are excluded, and strict mode returns only stated matches.
- The all-stages control (`experience` → "all") removes only its own query key and keeps every other filter (`OpportunityListingFilters.tsx` `setSingleParam`, `SearchFilters.tsx` `updateParam`).

## N-29: Pro value cannot rely on delayed mail (write-up; no pricing change)

**Current state.**
- **Prices.** Pro is ₹49/month or ₹499/year (`/plans`), matching the founder's decision.
- **Public promises.** `/pricing` and `lib/planFeatures.ts` promise only: follow unlimited companies, the daily digest, "company alerts after each daily crawl that finds a matching role", and a weekly career report, with sample emails shown. There is no AI, "instant" or guaranteed-hire wording.
- **Leftover feature keys.** The `/plans` API still returns feature keys `copilot`, `prediction`, `resume_match` and `instant_alerts` as true for Pro. They are not rendered, but they name deferred AI features. Rename or drop them when the entitlement model is next touched, so no client can render them as promises.
- **Email delivery.** It depends on Resend Free (100/day; worker budget 85/day with a 10-slot digest reserve) and on GitHub Actions schedules, which have run 6.5–8.6 h late (founder ruled to keep them).

**Founder-owned acceptance work.** Each of these needs accounts, money or a product decision:
1. Razorpay sandbox test of entitlements and checkout (N-23).
2. Staging delivery of a company alert and the weekly report within a measured SLO, which needs a staging environment (N-24/25).
3. A user-facing delivery-incident notice and support path.
4. Conversion, refund and cancellation tracking.
5. Pause aggressive upsells while email quota and backlog (ALERT-11, N-01) remain open.

**Recommendation.** Keep the "after each daily crawl" wording. Do not advertise Pro speed until the digest and alert send times are measured against a stated SLO.

## Observation outside this pass

On 2026-12-10 around 17:30 UTC, public pages took 2–17 s to first byte and 14–40+ s to finish. Examples: `/pricing` 66 s, `/` and `/jobs` over 40 s, `/faq` 2.6–14 s. The API answered `/plans` in 0.5 s, and a 1 MB Cloudflare download took 0.76 s on the same connection. This matches the site-speed work paused by the founder on 2026-12-10 and is left to that work.
