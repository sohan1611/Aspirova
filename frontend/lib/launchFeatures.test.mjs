import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

const fixture = JSON.parse(readFileSync(new URL("./eligibility-comparison-fixtures.json", import.meta.url), "utf8"));
const { compareEligibility, prefersLocation, readerDetails } = testModuleLoader()("lib/eligibilityComparison.ts");

for (const row of fixture.cases) {
  test("eligibility comparison: " + row.name, () => {
    const result = compareEligibility(row.facts, { ...fixture.profile, ...row.details });
    assert.equal(result.state, row.state);
    for (const dimension of result.dimensions) {
      assert.equal(dimension.quote, row.facts?.[dimension.key]?.evidence ?? null);
    }
    if (row.name === "unstated") assert.equal(result.reason, "Eligibility not stated");
    if (row.name === "batch-2028") assert.equal(result.reason, "Open to 2028 graduates");
    if (row.name === "undergraduate") assert.equal(result.reason, "Open to undergraduates");
  });
}

for (const { term, location, match } of fixture.preferred_location_cases) {
  test("preferred location uses literal text: " + term + " in " + location, () => {
    assert.equal(prefersLocation(location, [term]), match);
  });
}

test("preferred location chip gives way to match and conflict reasons", () => {
  const { EligibilityMatchChip } = testModuleLoader({ "@/lib/useEligibilityAccount": {} })("components/EligibilityComparison.tsx");
  const details = { ...fixture.profile, preferred_locations: ["bengaluru"] };
  function draw(name) {
    const { facts } = fixture.cases.find(row => row.name === name);
    return renderToStaticMarkup(createElement(EligibilityMatchChip, { details, facts, location: "Bengaluru, India" }));
  }
  assert.match(draw("unstated"), /In a place you prefer/);
  assert.match(draw("batch-2028"), /Open to 2028 graduates/);
  assert.match(draw("batch-2026"), /Listing names other graduation years/);
});

test("country alone is a browsing preference and clearing restores a neutral profile", () => {
  const cleared = { college: null, graduation_year: null, field_profile: { country: "IN", stage: null, degree: null } };
  assert.equal(readerDetails(cleared), null);
});

test("authenticated Matches bypass the public Next cache and keep profile details out of the URL", async () => {
  const seen = [];
  const publicPath = [];
  const load = testModuleLoader({
    "./listingFetch": { fetchListing: async url => { publicPath.push(url); return { items: [], total: 0 }; } },
  }, {
    fetch: async (url, options) => {
      seen.push({ url, options });
      return Response.json({ items: [], total: 0 });
    },
  });
  const { getForYou } = load("lib/api.ts");
  await getForYou({ terms: ["software"] }, undefined, "test-session");
  await getForYou({ terms: ["software"] });
  assert.equal(seen.length, 1);
  assert.equal(seen[0].options.cache, "no-store");
  assert.equal(seen[0].options.headers.Authorization, "Bearer test-session");
  assert.equal(seen[0].url, publicPath[0]);
  assert.equal(new URL(seen[0].url).search, "?terms=software");
});

test("collection See all links request the same discovery filters", async () => {
  const load = testModuleLoader({ "@/lib/api": { getFeed: async params => params }, react: { cache: fn => fn } });
  const { COLLECTIONS, collectionSeeAll } = load("lib/collections.ts");
  const { parseFeedRequest, loadFeedData } = load("lib/feedQuery.ts");
  const { parseResearchRequest, parseResearchQuery } = load("lib/researchQuery.ts");
  const { isIndexableBrowsePage } = load("lib/browse.ts");
  for (const config of Object.values(COLLECTIONS)) {
    const url = new URL(collectionSeeAll(config), "https://example.test");
    if (config.type === "programmes") {
      const request = parseResearchRequest(parseResearchQuery(url.searchParams));
      for (const [key, value] of Object.entries(config.filters)) assert.equal(request[key][0], value);
    } else {
      const actual = await loadFeedData(parseFeedRequest(url.searchParams));
      for (const [key, value] of Object.entries(config.filters)) assert.equal(actual[key], value);
    }
  }
  assert.equal(isIndexableBrowsePage(undefined), true);
  assert.equal(isIndexableBrowsePage(4), false);
  assert.equal(isIndexableBrowsePage(5), true);
});

test("collection tracking respects privacy signals and omits credentials", () => {
  for (const navigator of [{ doNotTrack: "1" }, { globalPrivacyControl: true }, {}]) {
    const sent = [];
    const { countFunnel } = testModuleLoader({}, {
      navigator, window: {},
      fetch: (_url, options) => { sent.push(options); return Promise.resolve(); },
    })("lib/funnel.ts");
    countFunnel("collection_visit", "upcoming-hackathons");
    assert.equal(sent.length, Object.keys(navigator).length ? 0 : 1);
    if (sent.length) {
      assert.equal(sent[0].credentials, "omit");
      assert.equal(sent[0].referrerPolicy, "no-referrer");
      assert.deepEqual(JSON.parse(sent[0].body), { event: "collection_visit", source: "upcoming-hackathons" });
    }
  }
});


test("collection origin stays in the tab and is sent only on the same listing's Apply action", async () => {
  const entries = new Map();
  const sessionStorage = {
    setItem: (key, value) => entries.set(key, value),
    getItem: key => entries.get(key),
    removeItem: key => entries.delete(key),
  };
  const seen = [];
  const load = testModuleLoader({ "./funnel": { funnelSource: () => "direct" } }, {
    window: { sessionStorage },
    fetch: async url => { seen.push(new URL(url)); },
  });
  const { rememberCollectionOrigin } = load("lib/collectionSlugs.ts");
  const { pingOpportunityAction } = load("lib/api.ts");
  rememberCollectionOrigin("listing-x", "upcoming-hackathons");
  await pingOpportunityAction("listing-x", "gate");
  await pingOpportunityAction("listing-y", "apply");
  await pingOpportunityAction("listing-x", "apply");
  await pingOpportunityAction("listing-x", "apply");
  assert.deepEqual(seen.map(url => url.searchParams.get("origin")), [null, null, "upcoming-hackathons", null]);
});

test("blocked sessionStorage leaves collection navigation and Apply safe", () => {
  const { rememberCollectionOrigin, takeCollectionOrigin } = testModuleLoader({}, {
    window: { get sessionStorage() { throw new Error("blocked"); } },
  })("lib/collectionSlugs.ts");
  assert.doesNotThrow(() => rememberCollectionOrigin("listing-x", "upcoming-hackathons"));
  assert.equal(takeCollectionOrigin("listing-x"), undefined);
});

test("Trust build failures show the unavailable state and a failed refresh cannot produce an outage snapshot", async () => {
  const env = { NEXT_PHASE: "phase-production-build" };
  let status = 503;
  const load = testModuleLoader({}, {
    process: { env },
    fetch: async () => Response.json({
      sources: [{ name: "Lever", type: "Employer career pages", covers: "Employer pages",
        open_listings: 10, last_completed_at: null, state: "partial", limitation: "",
        boards_checked: 290, boards_total: 310 }],
    }, { status, headers: status === 503 ? { "Cache-Control": "no-store" } : {} }),
  });
  const { default: TrustPage, revalidate } = load("app/trust/page.tsx");
  assert.equal(revalidate, 3600);
  assert.match(renderToStaticMarkup(await TrustPage()), /Source status is not available/);
  env.NEXT_PHASE = "phase-production-server";
  await assert.rejects(TrustPage, /503/);
  status = 200;
  const recovered = renderToStaticMarkup(await TrustPage());
  assert.match(recovered, /Partly working/);
  assert.match(recovered, /Reached 290 of 310 employer pages in the last crawl/);
});
