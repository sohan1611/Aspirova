# Aspirova — Claude Code onboarding

*This file auto-loads every session. Read it first, then `docs/`. It re-establishes the full working context on any machine.*

## What this is
**Aspirova** — an AI-powered career-intelligence platform for students that *auto-discovers* opportunities (internships/jobs/hackathons/fellowships) from public sources. **Not** a job board; companies never post here. Tagline: "Every opportunity. One place." Built by a student, intended to scale.

## The permanent role model (do not break this)
- **Claude Opus = Chief Architect / CPO / Data & AI Strategist.** Designs architecture, reviews work, makes decisions, writes planning/governance docs. **Never writes implementation code, never makes PRs, never modifies app files.**
- **Claude Sonnet = Lead Engineer.** Implements against the architect's handoffs. (OpenAI Codex could replace Sonnet later; the canon, not the agent, is authoritative.)
- Switch with `/model claude-opus-4-8` (architect) or `/model claude-sonnet-4-6` (engineer). The user drives which is active.
- **Cadence:** Opus hands off a phase → Sonnet builds it part-by-part (each part: implement → test → commit on a branch) → Sonnet writes a Phase Report → user pings Opus to review and issue the next phase.

## The canon is law
`docs/` is the single source of truth. `docs/README.md` is the index + append-only **Decision log** (never contradict a **Binding** row without an architect amendment). Docs 01-08 cover product/architecture/data/crawler/AI/pricing/roadmap/governance. Phase handoffs + reports live in `docs/handoffs/`. **`docs/codebase-guide.md` is the map of the code** (package boundaries, data flows, how-to recipes, local testing); keep it current when you move things. **Doc 08 §3 HARD RULES are the merge gate.**

## Where things stand (2027-01-02)
*Every session reads this first, so keep it current: when a decision-log row changes something here,
update it in the same PR.*

- **Live.** Backend on **Render Singapore** (`https://aspirova-api.onrender.com`), frontend on
  **Cloudflare Workers** (Worker `aspirova-web`, OpenNext, Workers Paid $5/mo) at
  **`https://www.aspirova.org`** since 2026-12-02, and its `/_next/static/*` files on **Cloudflare
  Pages** at `static.aspirova.org` (2026-12-16). The crawler and scheduled emails run on
  **GitHub Actions**. DNS is on Cloudflare. The public pages answered 200 on 2027-01-02.
- **Database: self-managed Postgres 17 on a DigitalOcean droplet, `aspirova-db`,
  `168.144.242.186`, Singapore (SGP1), ~₹810/mo** (since 2026-10-21). **Supabase serves only Auth
  and Storage (resume PDFs)**, on its Free plan. The app connects as `aspirova_app` (not a
  superuser) over TLS; operate the box over SSH as root. Provisioning, rollback and disaster
  recovery are in `infra/db/RUNBOOK.md`. **Never run tests or write scripts against it. It is
  production.**
- **Scale:** about 61,500 open listings from **19 sources** and 5,700 companies (public `/stats`,
  2027-01-02). It counts open listings only, so totals from before 2026-11-03 are not comparable.
  Sign-in is by Google, GitHub or email.
- **The binding constraint is DISTRIBUTION, not engineering** (founder's ruling; the 2026-11-16 row
  on the Apply gate says the same of sign-ups). Weigh any proposed supply-side work against that.
  This repo is public, so keep user numbers out of this file.

### Changed since September
*Each date is a row in the [decision log](docs/README.md). Read the row before touching that area;
how the code works is in the [codebase guide](docs/codebase-guide.md).*

- **Plans:** Pro sells only what runs (2026-11-03), and Pro is the only plan on sale; Pro Lite is
  closed to new sales (2026-12-04). Checkout is off on the live site: `/pricing` offers a waitlist
  until `NEXT_PUBLIC_PAYMENTS_ENABLED` is `true`.
- **Applying needs sign-in; reading stays public** (2026-11-02, extended to every application link
  2026-12-10).
- **Listing pages are rendered India-first on the server** (2026-12-14).
- **Readers must agree to the digest** (2026-12-23): accounts created since 24 December get none until
  they say yes. The rule is in `backend/core/digest_consent.py`.
- **Email is moving from Resend to Cloudflare Email Sending, one group at a time, with Resend removed
  last** (2026-12-23). The `EMAIL_CLOUDFLARE_GROUPS` setting says which groups have moved. Digests and
  weekly reports use Cloudflare only for readers with a stored yes.
- **The API runs six database queries at a time** (2026-12-23). Raise that only with the database's CPU.

### Rulings that still bind day-to-day
- **Lever-2 (moving the DB *for latency*) stays CLOSED.** Re-measured 2026-09-04: the variance
  was database CPU, not the Mumbai hop, so fix query shape. The 2026-10-21 move was for **cost**.
  It landed in Singapore only because Render runs there (decision log, 2026-10-21).
- **Absence is evidence only when the crawl that missed a listing could have seen it.** An aggregator
  may retire on absence only if it is in `FULL_INVENTORY_SOURCES`. A company board is judged on its
  own successful, complete run, never on another board's (2026-12-23, F04/F05); Workday and Amazon
  searches never prove absence. See `backend/pipeline/expire.py`. Violating this closed ~2,000 live
  jobs in one crawl.
- **All AI remains deferred by founder ruling.** Deterministic paths only; anything that writes
  `summary` must respect `meta.summary_source` so the AI upgrade is not foreclosed.
- **Nothing ships on a green gate alone** (decision log, 2026-08-17): exercise a change against real
  production data or a real rendered DOM and record the numbers in the PR.

## Local setup (after clone/unzip on a new machine)
- **Backend:** Python 3.12+ and `uv`. `cd backend && uv sync`, then `uv run uvicorn api.main:app --reload`. Tests: `uv run pytest`. Migrations: `uv run alembic upgrade head`.
- **Frontend:** Node + `pnpm`. `cd frontend && pnpm install`, then `pnpm dev`.
- **Secrets (NOT in git — must be present locally):** `backend/.env` (`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY`, `CORS_ORIGINS`) and `frontend/.env.local` (`NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`). Templates: `backend/.env.example`, `frontend/.env.local.example`.
- **Also needed:** `git`, `gh` (GitHub CLI — used for crawl workflow triggers + PRs). Never commit `.venv/`, `node_modules/`, or any `.env*` (except the `.example` files).
- **Keep the folder tidy:** new worktrees go under `.claude/worktrees/`, never beside the repo in Downloads. `_local/` is git-ignored and holds the founder's private PDFs and reports; the repo is public, so never move anything out of it into a tracked path. Dated outside audits live in `docs/audits/`.

## Git conventions (strict — user preference)
- Commit as **`sohan1611`** (`sohanmandal1611@gmail.com`). **Never** add a `Co-Authored-By: Claude` trailer. **Never** add Dependabot. Only `sohan1611` should appear as a contributor.
- Branch for changes; commit/push when the work for a part is done and green (ruff + black + pytest for backend; eslint + tsc for frontend).

## Cloud infra (all under the user's accounts; secrets already configured)
DigitalOcean (Singapore droplet, the app database, daily backups) · Supabase (Mumbai, Auth + Storage only) · Render (Singapore, $7 Starter, `render.yaml` blueprint) · Cloudflare (DNS, WAF, Workers Paid $5: frontend; Pages `aspirova-static`: static files; R2 `aspirova-next-cache`, D1 `aspirova-next-tags`; Email Sending) · Vercel (domain registrar only) · GitHub Actions (crawler + CI). `DATABASE_URL` (the droplet) and `SUPABASE_DB_URL` (Supabase, used only for the nightly Auth backup) are GitHub Actions secrets. The code also integrates Resend (email, being replaced by Cloudflare Email Sending), Razorpay (payments, switched off on the live site), Upstash Redis (optional cache and rate limits) and R2 (backups and company logos).
