# Frontend release and rollback

## Release

Merging frontend changes to `master` starts the **Deploy frontend to Cloudflare**
workflow. The deploy job builds and deploys the Worker with the full commit SHA
in the `X-Aspirova-Release` response header. After deploy succeeds, the release
run calls **Production smoke** at that same SHA. The smoke suite waits for the
expected header on both `/about` and `/` before the browser checks.

Read both `X-Aspirova-Release` values under **Observed production releases**
in the Production smoke job summary. To inspect them directly, request frontend
`HEAD /about` with a fresh query and API `GET /health`.

```sh
curl -sSI "https://www.aspirova.org/about?release=$(date +%s)"
curl -sS -D - -o /dev/null https://aspirova-api.onrender.com/health
```

The API stamp comes from Render's `RENDER_GIT_COMMIT`. Scheduled smoke warns
when a stamp differs from the latest commit affecting that service on `master`.

The production Cloudflare zone injects Web Analytics. For production builds
outside Actions, set `NEXT_PUBLIC_CF_ZONE_WEB_ANALYTICS=1` in the build
environment. Other hosts can use `NEXT_PUBLIC_CF_BEACON_TOKEN` for manual setup.

## Optional static asset host

`STATIC_ASSET_ORIGIN` sets Next.js's production asset prefix to an HTTPS origin
such as `https://static.aspirova.org`. Configure that host to pull through only
`/_next/static/*` from `https://www.aspirova.org` at the same paths. It must send
`Access-Control-Allow-Origin: *`, preserve the origin's `Cache-Control`, and
avoid caching error responses.

Render caches only files it hosts, not files it pulls through, so a Render host needs
its own copies (`infra/static-host/`). That copy step is not wired into the deploy yet.

To enable it, set the repository's `STATIC_ASSET_ORIGIN` GitHub Actions variable
and run **Deploy frontend to Cloudflare**. To return to serving assets from the
site origin, delete the variable and run the same workflow again.

## Failed release

Open the failed Actions run and check which job failed. A deploy failure points
to the credential check or the install, build, or deploy logs. A smoke failure
means the deploy job succeeded and verification failed. Check the failing
assertion and the uploaded `prod-smoke-*` evidence for the last observed SHA,
HTTP details, or browser errors. GitHub Actions sends the failed-run notification.

## Manual rollback

From `frontend/`, with an authorized Cloudflare API token, list the Worker
deployments and roll back to the last known-good version ID.

```sh
npx wrangler deployments list
npx wrangler rollback <version-id>
```

Run **Production smoke** via `workflow_dispatch` with `expected_sha` empty. The
rolled-back build carries its own older SHA.

ISR entries in R2 survive rollback. Pages re-render on their normal revalidation
schedule. Use the existing `/api/revalidate` route for a tag purge.

A rollback drill has yet to be performed.
