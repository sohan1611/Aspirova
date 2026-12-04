# Frontend release and rollback

## Release

Merging frontend changes to `master` starts the **Deploy frontend to Cloudflare**
workflow. The deploy job builds and deploys the Worker with the full commit SHA
in the `X-Aspirova-Release` response header. After deploy succeeds, the release
run calls **Production smoke** at that same SHA. The smoke suite waits for the
expected header on both `/about` and `/` before the browser checks.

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
