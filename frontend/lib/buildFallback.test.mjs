import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { PHASE_PRODUCTION_BUILD } from "next/constants.js";
import { testModuleLoader } from "../scripts/test-module.mjs";

const offline = async () => { throw new Error("API unavailable"); };
const count = data => data.items.length;

const hostedBuild = { NEXT_PHASE: PHASE_PRODUCTION_BUILD, ASPIROVA_HOSTED_BUILD: "1" };
function retryHarness(env = hostedBuild, timer, overrides = {}) {
  const waits = [], logs = [];
  const pending = new Map();
  let nextTimer = 0;
  const load = testModuleLoader(overrides, {
    process: { env },
    console: { error: line => logs.push(line) },
    setTimeout(resolve, delay) {
      const id = ++nextTimer;
      pending.set(id, { resolve, delay });
      if (delay !== 40_000) {
        waits.push(delay);
        if (timer) timer(resolve);
        else resolve();
      }
      return id;
    },
    clearTimeout: id => pending.delete(id),
  });
  const expireBudget = () => {
    const budget = [...pending.values()].find(timer => timer.delay === 40_000);
    assert.ok(budget, "the whole read has one 40s deadline");
    budget.resolve();
  };
  return { load, waits, logs, pending, expireBudget, withBuildFallback: load("lib/buildFallback.ts").withBuildFallback };
}

test("Hosted build waits before retrying a timeout, then returns the loaded snapshot", async () => {
  const timers = [];
  const harness = retryHarness(hostedBuild, resolve => timers.push(resolve));
  const data = { items: [1], loadedAt: 123 };
  let calls = 0;
  const result = harness.withBuildFallback(async () => {
    if (++calls === 1) throw new DOMException("https://example.org/?private=data", "TimeoutError");
    return data;
  }, count);
  await new Promise(setImmediate);
  assert.equal(calls, 1);
  assert.deepEqual(harness.waits, [3_000]);
  timers.shift()();
  const state = await result;
  assert.equal(calls, 2);
  assert.equal(state.status, "results");
  assert.equal(state.data, data);
  assert.equal(state.loadedAt, 123);
  assert.equal(state.error, null);
  assert.deepEqual(harness.logs, ["[build] API read failed (TimeoutError), retrying in 3s (attempt 2/3)"]);
});

test("Hosted build honours both waits then renders failed/null after three transient failures", async () => {
  const timers = [];
  const harness = retryHarness(hostedBuild, resolve => timers.push(resolve));
  const errors = [new DOMException("slow", "TimeoutError"), new DOMException("aborted", "AbortError"), new TypeError("fetch failed")];
  let calls = 0;
  const result = harness.withBuildFallback(async () => { throw errors[calls++]; }, count);
  await new Promise(setImmediate);
  assert.equal(calls, 1);
  assert.deepEqual(harness.waits, [3_000]);
  timers.shift()();
  await new Promise(setImmediate);
  assert.equal(calls, 2);
  assert.deepEqual(harness.waits, [3_000, 8_000]);
  timers.shift()();
  const state = await result;
  assert.equal(state.status, "failed");
  assert.equal(state.data, null);
  assert.equal(state.loadedAt, null);
  assert.equal(Object.hasOwn(state, "total"), false);
  assert.equal(harness.pending.size, 0);
  assert.equal(calls, 3);
  assert.deepEqual(harness.logs, [
    "[build] API read failed (TimeoutError), retrying in 3s (attempt 2/3)",
    "[build] API read failed (AbortError), retrying in 8s (attempt 3/3)",
    "[build] API read unavailable; rendering recovery shell",
  ]);
});

test("Cloudflare hosted builds retry transient failures and render a recovery shell", async () => {
  const harness = retryHarness({ NEXT_PHASE: PHASE_PRODUCTION_BUILD, ASPIROVA_HOSTED_BUILD: "1" });
  let calls = 0;
  const state = await harness.withBuildFallback(async () => {
    calls++;
    throw new Error("Couldn't load results: 503");
  }, count);
  assert.equal(calls, 3);
  assert.deepEqual(harness.waits, [3_000, 8_000]);
  assert.equal(state.status, "failed");
  assert.equal(state.data, null);
});

for (const phase of ["read", "wait", "retry"]) {
  test(`Hosted build budget bounds a stalled ${phase} and stops further attempts`, async () => {
    const timers = [];
    const harness = retryHarness(hostedBuild, resolve => timers.push(resolve));
    let calls = 0;
    let activeSignal;
    const result = harness.withBuildFallback(async signal => {
      activeSignal = signal;
      calls++;
      if (phase !== "read" && calls === 1) throw new Error("Couldn't load results: 503");
      return new Promise(() => {});
    }, count);
    await new Promise(setImmediate);
    if (phase === "retry") {
      timers.shift()();
      await new Promise(setImmediate);
    }
    harness.expireBudget();
    const state = await result;
    assert.equal(state.status, "failed");
    assert.equal(state.data, null);
    assert.equal(activeSignal.aborted, true);
    assert.equal(activeSignal.reason.name, "TimeoutError");
    assert.equal(calls, phase === "retry" ? 2 : 1);
    assert.equal(harness.pending.size, 0);
  });
}

for (const status of [429, 500, 502, 503, 504, 599]) {
  for (const representation of ["listJson", "status"]) {
    test(`Hosted build retries HTTP ${status} from ${representation}`, async () => {
      const harness = retryHarness();
      let calls = 0;
      const data = { items: [1] };
      const state = await harness.withBuildFallback(async () => {
        if (++calls > 1) return data;
        if (representation === "status") throw Object.assign(new Error("HTTP failure"), { status });
        return harness.load("lib/listState.ts").listJson(new Response(null, { status }));
      }, count);
      assert.equal(state.data, data);
      assert.equal(calls, 2);
      assert.deepEqual(harness.waits, [3_000]);
      assert.deepEqual(harness.logs, [`[build] API read failed (HTTP ${status}), retrying in 3s (attempt 2/3)`]);
    });
  }
}

test("home feed forwards the build deadline signal through to the listing fetch", async () => {
  let fetchSignal;
  const harness = retryHarness(hostedBuild, undefined, {
    "./listingFetch": { fetchListing(_url, _seconds, _shape, signal) {
      fetchSignal = signal;
      return new Promise(() => {});
    } },
  });
  const feed = harness.load("lib/feedQuery.ts");
  const result = harness.withBuildFallback(signal => feed.loadFeedData(feed.defaultFeedRequest(), 21600, signal), count);
  await new Promise(setImmediate);
  assert.equal(fetchSignal.aborted, false);
  harness.expireBudget();
  assert.equal((await result).status, "failed");
  assert.equal(fetchSignal.aborted, true);
});

for (const message of ["fetch failed", "Failed to fetch", "NetworkError when attempting to fetch resource."]) {
  test("Hosted build retries fetch TypeError: " + message, async () => {
    const harness = retryHarness();
    let calls = 0;
    const state = await harness.withBuildFallback(async () => {
      if (++calls === 1) throw new TypeError(message);
      return { items: [1] };
    }, count);
    assert.equal(state.status, "results");
    assert.equal(calls, 2);
    assert.deepEqual(harness.waits, [3_000]);
  });
}

for (const error of [
  new Error("coding bug"), new TypeError("Cannot read properties of undefined"),
  new SyntaxError("Invalid JSON"), new Error("Couldn't load results: 404"),
  Object.assign(new Error("HTTP failure"), { status: 404 }),
  ...[400, 401, 403, 422].map(status => Object.assign(new Error("HTTP failure"), { status })),
  Object.assign(new Error("HTTP failure"), { status: 600 }),
  new Error("Unknown failure: 503"), { message: "unknown" },
]) {
  test("Hosted build immediately throws non-transient failure: " + error.message, async () => {
    const harness = retryHarness();
    let calls = 0;
    await assert.rejects(harness.withBuildFallback(async () => { calls++; throw error; }, count), actual => actual === error);
    assert.equal(calls, 1);
    assert.deepEqual(harness.waits, []);
    assert.deepEqual(harness.logs, []);
  });
}

for (const hostedFlag of [undefined, "0"]) {
  test("CI/local build returns failed/null with ASPIROVA_HOSTED_BUILD=" + hostedFlag, async () => {
    const load = testModuleLoader({}, { process: { env: { NEXT_PHASE: PHASE_PRODUCTION_BUILD, ASPIROVA_HOSTED_BUILD: hostedFlag } } });
    const state = await load("lib/buildFallback.ts").withBuildFallback(offline, count);
    assert.equal(state.status, "failed");
    assert.equal(state.data, null);
    assert.equal(state.loadedAt, null);
    assert.equal(Object.hasOwn(state, "total"), false);
  });
}

for (const env of [
  { NEXT_PHASE: PHASE_PRODUCTION_BUILD },
  { NEXT_PHASE: "phase-production-server" },
  {},
  { NEXT_PHASE: PHASE_PRODUCTION_BUILD, ASPIROVA_HOSTED_BUILD: "0" },
  { NEXT_PHASE: "phase-production-server", ASPIROVA_HOSTED_BUILD: "1" },
]) {
  test("transient failure never retries outside a hosted build: " + JSON.stringify(env), async () => {
    const harness = retryHarness(env);
    const error = new DOMException("slow", "TimeoutError");
    let calls = 0;
    const result = harness.withBuildFallback(async () => { calls++; throw error; }, count);
    if (env.NEXT_PHASE === PHASE_PRODUCTION_BUILD) {
      const state = await result;
      assert.equal(state.status, "failed");
      assert.equal(state.data, null);
    } else {
      await assert.rejects(result, actual => actual === error);
    }
    assert.equal(calls, 1);
    assert.deepEqual(harness.waits, []);
    assert.deepEqual(harness.logs, []);
  });
}

test("Hosted build preserves genuine zero without retrying", async () => {
  const harness = retryHarness();
  const data = { items: [], total: 0 };
  let calls = 0;
  const state = await harness.withBuildFallback(async () => { calls++; return data; }, count);
  assert.equal(state.status, "empty");
  assert.equal(state.data, data);
  assert.equal(state.data.total, 0);
  assert.equal(state.error, null);
  assert.equal(calls, 1);
  assert.deepEqual(harness.waits, []);
  assert.deepEqual(harness.logs, []);
});

for (const env of [
  { NEXT_PHASE: "phase-production-server" },
  {},
  { NEXT_PHASE: PHASE_PRODUCTION_BUILD, ASPIROVA_HOSTED_BUILD: "1" },
  { NEXT_PHASE: "phase-production-server", ASPIROVA_HOSTED_BUILD: "1" },
]) {
  test("Hosted builds and runtime rethrow " + JSON.stringify(env), async () => {
    const load = testModuleLoader({}, { process: { env } });
    await assert.rejects(load("lib/buildFallback.ts").withBuildFallback(offline, count), /API unavailable/);
  });
}

test("successful true zero remains empty even in an offline-capable build", async () => {
  const load = testModuleLoader({}, { process: { env: { NEXT_PHASE: PHASE_PRODUCTION_BUILD } } });
  const data = { items: [], total: 0 };
  const state = await load("lib/buildFallback.ts").withBuildFallback(async () => data, count);
  assert.equal(state.status, "empty");
  assert.equal(state.data, data);
});

test("a null default prerender automatically loads the client store on mount", async () => {
  let calls = 0;
  const load = testModuleLoader({ react: {
    useCallback: fn => fn,
    useEffect: effect => effect(),
    useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
  } });
  const listing = load("lib/listingResults.ts");
  const fetch = async () => { calls++; return { items: [{ slug: "healed" }], total: 1 }; };
  const view = () => listing.useListingResults("/", "", false, fetch, null);
  assert.equal(view().settled, null);
  await new Promise(setImmediate);
  assert.equal(view().settled.status, "results");
  assert.equal(view().settled.data.items[0].slug, "healed");
  assert.equal(calls, 1);
});

test("an existing successful default prerender makes no mount-time request", async () => {
  let calls = 0;
  const load = testModuleLoader({ react: {
    useCallback: fn => fn,
    useEffect: effect => effect(),
    useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
  } });
  load("lib/listingResults.ts").useListingResults("/", "", false, async () => { calls++; }, { items: [], total: 0 });
  await new Promise(setImmediate);
  assert.equal(calls, 0);
});

const component = fn => ({ __esModule: true, default: fn });
const hidden = component(() => null);

test("home prerender keeps healthy blocks when the landing read exhausts its build budget", async () => {
  const overrides = Object.fromEntries([
    "FeedGrid", "FeedNavigation", "MostViewed", "RecentlyViewed", "HomeDesk",
    "SignedOutHero", "TopCompanies",
  ].map(name => ["@/components/" + name, hidden]));
  const harness = retryHarness(hostedBuild, undefined, {
    ...overrides,
    "@/components/ListingFeedback": {
      ListingUnavailable: () => React.createElement("p", null, "Unavailable feed"),
    },
    "@/components/FeedResults": component(({ initialData }) =>
      React.createElement("p", null, initialData === null ? "Unavailable feed" : "Loaded feed")),
    "@/components/StatsBar": component(() => React.createElement("p", null, "Stats stayed")),
    "@/lib/api": {
      getStats: async () => ({ opportunities: 1 }),
      getTrending: async () => ({ items: [] }),
      getFeed: async () => ({ items: [] }),
    },
    "@/lib/feedQuery": {
      defaultFeedRequest: () => ({ cols: 3 }),
      loadFeedData: () => new Promise(() => {}),
    },
    "@/lib/hiringCalendar": {
      parseCalendarParams: () => ({ from: "2026-11-25" }),
      todayIST: () => "2026-11-25",
      fetchCalendar: async () => ({ items: [] }),
    },
  });
  const rendering = harness.load("app/(feed)/page.tsx").default();
  await new Promise(setImmediate);
  assert.equal(harness.pending.size, 1);
  harness.expireBudget();
  const html = renderToStaticMarkup(await rendering);
  assert.match(html, /Unavailable feed/);
  assert.match(html, /Stats stayed/);
  assert.equal(harness.pending.size, 0);
});

for (const kind of ["programme", "companies", "company"]) {
  test("offline " + kind + " shell fetches on mount and heals without Retry", async () => {
    const slots = []; let index = 0; const effects = []; let calls = 0;
    const request = async () => {
      calls++;
      if (kind === "companies") return Array.from({ length: 121 }, (_, index) => ({
        slug: `company-${index + 1}`,
        name: `Employer ${index + 1}`,
        active_count: 1,
      }));
      if (kind === "company") return { company: { name: "Acme", slug: "acme" }, items: [{ slug: "engineer" }], total: 1 };
      return { items: [{ slug: "summer", name: "Summer programme" }], total: 1 };
    };
    const load = testModuleLoader({
      react: {
        Fragment: React.Fragment,
        useCallback: fn => fn,
        useState(initial) {
          const slot = index++;
          if (!(slot in slots)) slots[slot] = typeof initial === "function" ? initial() : initial;
          return [slots[slot], value => { slots[slot] = typeof value === "function" ? value(slots[slot]) : value; }];
        },
        useEffect: effect => effects.push(effect),
      },
      "next/link": component(({ children, href }) => React.createElement("a", { href }, children)),
      "@/lib/api": { getProgrammes: request, getCompanies: request, getCompanyPage: request },
      "@/components/CompanyFavicon": hidden,
      "@/components/ui/button": { Button: ({ children }) => children },
      "@/components/CompanyOpportunities": component(({ data }) => React.createElement("p", null, data.company.name)),
      "@/components/ProgrammeCard": component(({ programme }) => React.createElement("p", null, programme.name)),
      "@/components/ProgrammeAlmanac": hidden,
      "@/components/ListingFeedback": {
        ListingFailure: () => React.createElement("p", null, "Couldn't load results. Retry"),
        ListingEmpty: () => React.createElement("p", null, "True zero"),
        ListingSnapshotNotice: () => null,
      },
    });
    const exports = load("components/BuildListingRecovery.tsx");
    const render = () => {
      index = 0;
      return kind === "programme" ? exports.ProgrammeBuildRecovery({ params: { category: ["fellowship"] } })
        : kind === "companies" ? exports.CompaniesBuildRecovery({ page: 2 }) : exports.CompanyBuildRecovery({ slug: "acme", page: 1, limit: 20 });
    };
    assert.match(renderToStaticMarkup(render()), /Couldn&#x27;t load results/);
    effects.splice(0).forEach(effect => effect());
    await new Promise(setImmediate);
    const html = renderToStaticMarkup(render());
    if (kind === "companies") {
      assert.match(html, /Page 2 of 2/);
      assert.match(html, /Employer 121<\/h2>/);
      assert.doesNotMatch(html, /Employer 120<\/h2>/);
      assert.match(html, /href="\/companies">Previous/);
    } else {
      assert.match(html, kind === "programme" ? /Summer programme/ : /Acme/);
    }
    assert.doesNotMatch(html, /True zero|Couldn&#x27;t load results/);
    assert.equal(calls, 1);
  });
}
