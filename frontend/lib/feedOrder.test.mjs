import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { resolveFeedOrder, SERVER_DEFAULT_COUNTRY } = testModuleLoader()("lib/feedOrder.ts");

for (const [preference, hydrated, shouldRefetch, preferCountry] of [
  ["IN", false, false, "IN"],
  ["US", false, false, "IN"],
  [null, false, false, "IN"],
  ["IN", true, false, "IN"],
  ["US", true, true, "US"],
  [null, true, true, undefined],
]) {
  test(`feed ordering: preference=${preference}, hydrated=${hydrated}`, () => {
    const order = resolveFeedOrder(preference, hydrated);
    assert.equal(order.shouldRefetch, shouldRefetch);
    assert.equal(order.prefer_country, preferCountry);
  });
}

test("feed preference defaults to India until hydration, then honors storage and the global toggle", () => {
  let hydrated = false;
  let storedCountry = "US";
  let zone = "Asia/Kolkata";
  const storage = new Map([["aspirova.feedOrder", "global"]]);
  const load = testModuleLoader({
    react: { useSyncExternalStore: (_subscribe, read, readServer) => (hydrated ? read() : readServer()) },
    "@/lib/country": { useStoredCountryCode: () => storedCountry },
    "@/lib/useHydrated": { useHydrated: () => hydrated },
  }, {
    Intl: {
      DateTimeFormat: () => ({ resolvedOptions: () => ({ timeZone: zone }) }),
      DisplayNames: Intl.DisplayNames,
    },
    Event,
    window: {
      localStorage: {
        getItem: key => storage.get(key),
        setItem: (key, value) => storage.set(key, value),
        removeItem: key => storage.delete(key),
      },
      dispatchEvent() {},
    },
  });
  const { setGlobalFeedOrder, useFeedPreference } = load("lib/feedPreference.ts");

  assert.equal(useFeedPreference().preferredCountry, "IN");
  hydrated = true;
  assert.equal(useFeedPreference().countryCode, "US");
  assert.equal(useFeedPreference().preferredCountry, null);
  setGlobalFeedOrder(false);
  assert.equal(useFeedPreference().preferredCountry, "US");
  setGlobalFeedOrder(true);
  assert.equal(useFeedPreference().preferredCountry, null);
  setGlobalFeedOrder(false);
  storedCountry = null;
  assert.equal(useFeedPreference().preferredCountry, "IN");
  zone = "Asia/Calcutta";
  assert.equal(useFeedPreference().preferredCountry, "IN");
  zone = "America/New_York";
  assert.equal(useFeedPreference().preferredCountry, null);
  storedCountry = "IN";
  assert.equal(useFeedPreference().preferredCountry, "IN");
});

test("listing requests wait for hydration even when the prerender was unavailable", async () => {
  let calls = 0;
  const load = testModuleLoader({ react: {
    useCallback: fn => fn,
    useEffect: effect => effect(),
    useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
  } });
  const { useListingResults } = load("lib/listingResults.ts");
  const fetch = async () => { calls++; return { items: [], total: 0 }; };

  useListingResults("/", "global", true, fetch, null, undefined, false).retry();
  await new Promise(setImmediate);
  assert.equal(calls, 0);
  useListingResults("/", "global", true, fetch, null, undefined, true);
  await new Promise(setImmediate);
  assert.equal(calls, 1);
});

test("home and paginated landing fetches share the ISR country default", async () => {
  const requests = [];
  const load = testModuleLoader({
    "@/lib/api": { getFeed: async (params, revalidate) => {
      requests.push({ params, revalidate });
      return { items: [] };
    } },
  });
  const { defaultFeedRequest, loadFeedData } = load("lib/feedQuery.ts");
  const landing = load("lib/landing.ts");

  await loadFeedData(defaultFeedRequest(), 21600);
  for (const name of ["JOBS_LANDING", "INTERNSHIPS_LANDING", "REMOTE_LANDING", "SCHOLARSHIPS_LANDING"]) {
    await landing.loadLandingPage(landing[name], 2);
    assert.equal(requests.at(-1).params.page, 2);
  }
  assert.equal(requests.length, 5);
  for (const { params, revalidate } of requests) {
    assert.equal(params.prefer_country, SERVER_DEFAULT_COUNTRY);
    assert.equal(revalidate, 21600);
  }
});
