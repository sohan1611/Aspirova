import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../../../scripts/test-module.mjs";

const secret = "test-revalidation-secret";

function harness({ configured = true } = {}) {
  const paths = [];
  const tags = [];
  const load = testModuleLoader({
    "next/cache": {
      revalidatePath: (...args) => { paths.push(args); },
      revalidateTag: (tag, profile) => { tags.push([tag, profile.expire]); },
    },
    "@/lib/landing": {
      REVALIDATABLE_LIST_PATHS: ["/", "/jobs", "/internships", "/remote", "/scholarships", "/competitions"],
      PAGINATED_LANDING_PATHS: ["/jobs", "/internships", "/remote", "/scholarships"],
    },
  }, {
    Buffer,
    process: { env: { REVALIDATE_SECRET: configured ? secret : undefined } },
  });
  const route = load("app/api/revalidate/route.ts");
  const { POST } = route;
  const request = (body, authorization = `Bearer ${secret}`) => POST(new Request("http://example.test/api/revalidate", {
    method: "POST",
    headers: { authorization, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }));
  return { request, POST, paths, tags, route };
}

test("revalidates unique valid opportunity paths and allowed list paths", async () => {
  const { request, paths } = harness();
  const response = await request({
    slugs: ["first-role", "first-role", "second-role", "bad,slug", "Uppercase", "a".repeat(121), "", null],
    paths: ["/jobs", "/jobs", "/competitions", "/not-allowed"],
  });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { revalidated: 2, paths: 2, purged: 2 });
  assert.deepEqual(paths, [
    ["/opportunity/first-role"], ["/opportunity/first-role/opengraph-image"],
    ["/opportunity/second-role"], ["/opportunity/second-role/opengraph-image"],
    ["/jobs"], ["/jobs/in/[place]", "page"], ["/jobs/role/[role]", "page"],
    ["/jobs/page/[n]", "page"], ["/competitions"],
  ]);
});

test("accepts paths alone and revalidates each paginated landing pattern", async () => {
  const { request, paths } = harness();
  const response = await request({ paths: ["/", "/jobs", "/internships", "/remote", "/scholarships"] });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { revalidated: 0, paths: 5, purged: 0 });
  assert.deepEqual(paths, [
    ["/"], ["/jobs"], ["/jobs/in/[place]", "page"], ["/jobs/role/[role]", "page"], ["/jobs/page/[n]", "page"],
    ["/internships"], ["/internships/in/[place]", "page"], ["/internships/role/[role]", "page"], ["/internships/page/[n]", "page"],
    ["/remote"], ["/remote/page/[n]", "page"], ["/scholarships"], ["/scholarships/page/[n]", "page"],
  ]);
});

for (const body of [{ slugs: [] }, { slugs: ["bad,slug", "UPPER"] }]) {
  test("skips path revalidation when no valid slugs remain: " + JSON.stringify(body), async () => {
    const { request, paths } = harness();
    const response = await request(body);
    assert.equal(response.status, 200);
    assert.equal((await response.json()).purged, 0);
    assert.deepEqual(paths, []);
  });
}

test("retains the 500-entry batch limit before slug deduplication", async () => {
  const { request, paths } = harness();
  const response = await request({ slugs: [...Array(500).fill("first-role"), "outside-batch"] });
  assert.deepEqual(await response.json(), { revalidated: 1, paths: 0, purged: 1 });
  assert.deepEqual(paths, [["/opportunity/first-role"], ["/opportunity/first-role/opengraph-image"]]);
});

test("keeps authentication, configuration and body checks ahead of cache changes", async () => {
  const { request, POST, paths, route } = harness();
  const wrong = await request({ slugs: ["role"] }, "Bearer wrong");
  assert.equal(wrong.status, 401);
  assert.equal(await wrong.text(), "");
  assert.equal(wrong.headers.get("cache-control"), "private, no-store");
  assert.equal(route.GET, undefined);
  assert.equal((await request({ slugs: ["role"] }, "")).status, 401);
  assert.equal((await request({})).status, 400);
  assert.equal((await request(null)).status, 400);
  assert.equal((await request({ slugs: "role" })).status, 400);
  assert.equal((await POST(new Request("http://example.test/api/revalidate", {
    method: "POST", headers: { authorization: `Bearer ${secret}` }, body: "invalid JSON",
  }))).status, 400);
  assert.equal((await harness({ configured: false }).request({ slugs: ["role"] })).status, 503);
  assert.deepEqual(paths, []);
});

test("expires affected public route patterns and cached API snapshots", async () => {
  const { request, paths, tags } = harness();
  await request({ paths: ["/companies", "/calendar", "/programmes", "/programme/[slug]", "/sitemap.xml", "/opportunity/sitemap", "/pricing", "/account"] });
  assert.deepEqual(paths, [
    ["/companies"], ["/companies/(directory)/page/[n]", "page"], ["/companies/[slug]", "page"], ["/companies/[slug]/page/[n]", "page"],
    ["/calendar"], ["/programmes"], ["/programme/[slug]", "page"], ["/sitemap.xml"], ["/pricing"],
  ]);
  assert.deepEqual(tags, [["companies", 0], ["company", 0], ["calendar", 0], ["programmes", 0], ["programme", 0], ["sitemap", 0], ["opportunity-sitemap", 0], ["plans", 0]]);
});
