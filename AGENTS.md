# Aspirova — Codex onboarding

*This file auto-loads every session. Read it first, then `docs/`. It re-establishes the full working context on any machine.*

## What this is
**Aspirova** — an AI-powered career-intelligence platform for students that *auto-discovers* opportunities (internships/jobs/hackathons/fellowships) from public sources. **Not** a job board; companies never post here. Tagline: "Every opportunity. One place." Built by a student, intended to scale.

## The permanent role model (do not break this)
- **Codex Opus = Chief Architect / CPO / Data & AI Strategist.** Designs architecture, reviews work, makes decisions, writes planning/governance docs. **Never writes implementation code, never makes PRs, never modifies app files.**
- **Codex Sonnet = Lead Engineer.** Implements against the architect's handoffs. (OpenAI Codex could replace Sonnet later; the canon, not the agent, is authoritative.)
- Switch with `/model Codex-opus-4-8` (architect) or `/model Codex-sonnet-4-6` (engineer). The user drives which is active.
- **Cadence:** Opus hands off a phase → Sonnet builds it part-by-part (each part: implement → test → commit on a branch) → Sonnet writes a Phase Report → user pings Opus to review and issue the next phase.

## The canon is law
`docs/` is the single source of truth. `docs/README.md` is the index + append-only **Decision log** (never contradict a **Binding** row without an architect amendment). Docs 01-08 cover product/architecture/data/crawler/AI/pricing/roadmap/governance. Phase handoffs + reports live in `docs/handoffs/`. **`docs/codebase-guide.md` is the map of the code** (package boundaries, data flows, how-to recipes, local testing); keep it current when you move things. **Doc 08 §3 HARD RULES are the merge gate.**

## Where things stand (2027-01-02)
- **Phases 1 and 2 are deployed.** See `CLAUDE.md` for current project status and the `docs/README.md` decision log for binding rulings.
  - Backend: FastAPI on **Render Singapore** → `https://aspirova-api.onrender.com`
  - Frontend: Next.js via OpenNext on **Cloudflare Workers Paid ($5/month)** → `https://www.aspirova.org`; `/_next/static/*` on **Cloudflare Pages** → `https://static.aspirova.org`
  - DB: **DigitalOcean Postgres (Singapore)**. Supabase (Mumbai) serves Auth and Storage. The crawler runs on **GitHub Actions** (repo `sohan1611/Aspirova`).

## Local setup (after clone/unzip on a new machine)
- **Backend:** Python 3.12+ and `uv`. `cd backend && uv sync`, then `uv run uvicorn api.main:app --reload`. Tests: `uv run pytest`. Migrations: `uv run alembic upgrade head`.
- **Frontend:** Node + `pnpm`. `cd frontend && pnpm install`, then `pnpm dev`.
- **Secrets (NOT in git — must be present locally):** `backend/.env` (`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY`, `CORS_ORIGINS`) and `frontend/.env.local` (`NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`). Templates: `backend/.env.example`, `frontend/.env.local.example`.
- **Also needed:** `git`, `gh` (GitHub CLI — used for crawl workflow triggers + PRs). Never commit `.venv/`, `node_modules/`, or any `.env*` (except the `.example` files).
- **Keep the folder tidy:** new worktrees go under `.claude/worktrees/`, never beside the repo in Downloads. `_local/` is git-ignored and holds the founder's private PDFs and reports; the repo is public, so never move anything out of it into a tracked path. Dated outside audits live in `docs/audits/`.

## Git conventions (strict — user preference)
- Commit as **`sohan1611`** (`sohanmandal1611@gmail.com`). **Never** add a `Co-Authored-By: Codex` trailer. **Never** add Dependabot. Only `sohan1611` should appear as a contributor.
- Branch for changes; commit/push when the work for a part is done and green (ruff + black + pytest for backend; eslint + tsc for frontend).

## Cloud infra
DigitalOcean (Singapore, Postgres) · Supabase (Mumbai, Auth and Storage) · Render (Singapore, $7 Starter, `render.yaml` blueprint) · Cloudflare (DNS, WAF, Worker `aspirova-web`, Pages `aspirova-static`, R2 incremental cache `aspirova-next-cache`, D1 tag cache `aspirova-next-tags`, Email Sending) · GitHub Actions (crawler + CI) · Vercel (domain registrar).

The `deploy-cloudflare` workflow deploys the frontend when a push to `master` touches `frontend/`. `DATABASE_URL` is a GitHub Actions secret.
