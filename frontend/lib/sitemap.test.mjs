import assert from "node:assert/strict";
import test from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("sitemap index XML escapes loc values and uses the canonical www origin", () => {
  const { buildSitemapIndex } = testModuleLoader()("lib/sitemap.ts");
  assert.equal(
    buildSitemapIndex([`/sitemap.xml?a=<&b="'>`]),
    [
      '<?xml version="1.0" encoding="UTF-8"?>',
      '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
      "  <sitemap><loc>https://www.aspirova.org/sitemap.xml?a=&lt;&amp;b=&quot;&apos;&gt;</loc></sitemap>",
      "</sitemapindex>",
    ].join("\n"),
  );
});

test("robots and the sitemap index advertise the same opportunity chunks", async () => {
  const load = testModuleLoader({}, {
    fetch: async () => Response.json({ total: 10001, page_size: 5000 }),
  });
  const route = load("app/sitemap-index.xml/route.ts");
  const robots = load("app/robots.ts");
  const response = await route.GET();
  assert.match(response.headers.get("content-type"), /^application\/xml\b/);
  assert.equal(route.revalidate, robots.revalidate);

  const expected = ["https://www.aspirova.org/sitemap.xml"];
  for (const id of [0, 1, 2, 3, 4]) {
    expected.push(`https://www.aspirova.org/opportunity/sitemap/${id}.xml`);
  }
  const locations = [...(await response.text()).matchAll(/<loc>(.*?)<\/loc>/g)];
  assert.deepEqual(locations.map(([, location]) => location), expected);
  assert.deepEqual(
    Array.from((await robots.default()).sitemap),
    ["https://www.aspirova.org/sitemap-index.xml", ...expected],
  );
});
