# Aspirova Frontend

Next.js (App Router) read UI: feed/search, SSR opportunity detail pages, basic auth, bookmarks.

**New here? Read [`../docs/codebase-guide.md`](../docs/codebase-guide.md)** (section 7 covers this app). **Then read [`../docs/`](../docs/README.md)** — that's the architecture canon this code must conform to.

## Setup

1. Copy `.env.local.example` to `.env.local` and fill in the Supabase anon key + URL (same project as `backend/.env`).
2. Make sure the backend is running (`cd ../backend && uv run uvicorn api.main:app --reload`).
3. Install dependencies: `pnpm install`
4. Run the dev server: `pnpm dev`
5. Open http://localhost:3000

## Lint

```
pnpm lint
```

## Tests

```
pnpm test        # every *.test.mjs under app/, components/, lib/ and scripts/
npx tsc --noEmit # type check
```

Unit tests use Node's built-in runner. `scripts/test-module.mjs` loads the real
TypeScript modules with explicit stand-ins for Next.js and network calls, so the
tests need no build, no API and no browser. CI runs `pnpm test` on every push.
