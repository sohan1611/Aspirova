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

`STATIC_ASSET_ORIGIN` lets Next.js load `/_next/static/*` from Cloudflare Pages.
The workflow publishes and verifies the files before it deploys the Worker.

To turn it on, set the GitHub Actions repository variable `STATIC_ASSET_ORIGIN`
to `https://static.aspirova.org` and run **Deploy frontend to Cloudflare**. To
turn it off, delete the variable and run the workflow again.

If the publish fails, the old Worker stays live. To ship with assets served by
the Worker, delete the variable and rerun the workflow. A Worker rollback keeps
working for 30 days because Pages carries over files from earlier releases.

Keep the `static.aspirova.org` DNS record on **DNS only**. Proxying it sends the files back
through Europe for visitors in India.

Keep **Early Hints** on in Cloudflare (aspirova.org, Speed, Settings, Content Optimization).
Every page names the static host in a `Link` header, and Early Hints sends that to the browser
while the page is being prepared. Without it, first paint waits for a new connection.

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
