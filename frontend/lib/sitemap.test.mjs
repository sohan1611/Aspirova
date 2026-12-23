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

test("public routes canonicalize to their path and private routes stay out of the index", async () => {
  const load = testModuleLoader({
    "@/lib/planCatalogFallback.json": [],
    "@/lib/api": {
      getFeed: async () => ({ items: [], total: 5 }),
      getCompanyPage: async slug => ({ company: { slug, name: "Example" }, items: [] }),
      getProgramme: async slug => ({ slug, name: "Example programme" }),
      getOpportunity: async slug => ({ slug, title: "Example role", description_raw: "Role", status: "active" }),
    },
  }, { URL });
  const publicRoutes = [
    ["/", "(feed)/page"], ["/pricing", "pricing/page"], ["/referral", "referral/page"],
    ["/faq", "faq/page"], ["/about", "about/page"], ["/contact", "contact/page"],
    ["/terms", "terms/page"], ["/privacy", "privacy/page"], ["/refunds", "refunds/page"],
    ["/companies", "companies/(directory)/page"], ["/programmes", "programmes/page"],
    ["/remote", "remote/page"], ["/research", "research/page"], ["/scholarships", "scholarships/page"],
    ["/jobs", "jobs/page"], ["/internships", "internships/page"], ["/competitions", "competitions/page"],
    ["/calendar", "calendar/page"], ["/companies/example", "companies/[slug]/page", { slug: "example" }],
    ["/programme/example", "programme/[slug]/page", { slug: "example" }],
    ["/opportunity/example", "opportunity/[slug]/page", { slug: "example" }],
    ["/internships/in/mumbai", "internships/in/[place]/page", { place: "mumbai" }],
  ];
  for (const [path, file, params] of publicRoutes) {
    const route = load(`app/${file}.tsx`);
    const metadata = route.metadata ?? await route.generateMetadata({
      params: Promise.resolve(params ?? {}),
      searchParams: Promise.resolve({ utm_source: "reddit", ref: "code", q: "research", page: "2" }),
    });
    const canonical = new URL(metadata.alternates.canonical, "https://www.aspirova.org");
    assert.equal(canonical.href, `https://www.aspirova.org${path}`, file);
  }

  for (const path of ["account/layout", "saved/layout", "notifications/layout", "reset-password/layout", "report/status/page"]) {
    assert.equal(load(`app/${path}.tsx`).metadata.robots.index, false, path);
  }
});

test("browse pages and the sitemap share the five-result minimum", async () => {
  const load = testModuleLoader({
    "@/lib/api": {
      getFeed: async query => {
        const city = query.location?.[0];
        return { items: [], total: city === "Mumbai" ? 5 : 4 };
      },
    },
  }, {
    URL,
    fetch: async url => Response.json(url.endsWith("/sitemap-companies") ? [] : { items: [], total: 0 }),
  });
  const browse = load("lib/browse.ts");
  const cities = ["mumbai", "delhi"];
  const sitemap = await load("app/sitemap.ts").default();
  for (const city of cities) {
    const candidate = browse.browseConfig("internship", "place", city);
    const metadata = await browse.browseMetadata(candidate);
    const included = sitemap.some(entry => entry.url === `https://www.aspirova.org${candidate.path}`);
    assert.equal(included, city === "mumbai");
    assert.equal(metadata.robots?.index === false, !included);
  }
  assert.ok(sitemap.some(({ url }) => url === "https://www.aspirova.org/referral"));
  assert.doesNotMatch(sitemap.map(({ url }) => url).join(" "), /\/saved|\/account|\/notifications|\/reset-password|\/report\/status|\?/);
});

test("a browse page whose count could not be read stays indexable and in the sitemap", async () => {
  const load = testModuleLoader({
    "@/lib/api": { getFeed: async () => { throw new Error("API unavailable"); } },
    "@/lib/buildFallback": { withBuildFallback: async () => ({ data: null }) },
  }, {
    URL,
    fetch: async url => Response.json(url.endsWith("/sitemap-companies") ? [] : { items: [], total: 0 }),
  });
  const browse = load("lib/browse.ts");
  const page = browse.browseConfig("internship", "place", "mumbai");
  assert.equal((await browse.browseMetadata(page)).robots, undefined);
  const urls = (await load("app/sitemap.ts").default()).map(({ url }) => url);
  assert.ok(browse.BROWSE_PAGES.every(({ path }) => urls.includes(`https://www.aspirova.org${path}`)));
});
