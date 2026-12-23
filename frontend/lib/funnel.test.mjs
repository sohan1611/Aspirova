import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

function setup({ search = "", prior, dnt, gpc, referrer = "" } = {}) {
  const calls = [];
  const local = new Map(prior ? [["aspirova:last-visit-day", prior]] : []);
  const session = new Map();
  const storage = map => ({
    getItem: key => map.get(key) ?? null,
    setItem: (key, value) => map.set(key, value),
  });
  const window = {
    location: { search, origin: "https://www.aspirova.org" },
    localStorage: storage(local),
    sessionStorage: storage(session),
  };
  const load = testModuleLoader({}, {
    URL, window,
    navigator: {
      doNotTrack: dnt, globalPrivacyControl: gpc,
      locks: { request: async (_key, take) => take() },
    },
    document: { referrer },
    fetch: async (url, init) => calls.push({ url, init, body: JSON.parse(init.body) }),
  });
  return { ...load("lib/funnel.ts"), calls, local, session, window };
}

test("campaign totals include only an allowlisted source and coarse event", () => {
  for (const [query, source] of [
    ["?utm_source=LINKEDIN", "linkedin"], ["?utm_source=private-person-value", "other"],
    ["?ref=PRIVATECODE&utm_source=linkedin", "referral"], ["?utm_campaign=PRIVATE", "other"],
  ]) {
    const tab = setup({ search: query });
    tab.countFunnelVisit(new URLSearchParams(query));
    assert.deepEqual(tab.calls.map(call => call.body), [{ event: "landing", source }]);
    assert.deepEqual([...tab.session.values()], [source]);
    assert.equal(tab.calls[0].init.referrerPolicy, "no-referrer");
    assert.equal(tab.calls[0].init.credentials, "omit");
    assert.equal(tab.calls[0].init.keepalive, true);
  }
});

test("plain landings are silent and return visits only count once per UTC day", () => {
  const fresh = setup();
  fresh.countFunnelVisit(new URLSearchParams());
  assert.deepEqual(fresh.calls, []);
  const tab = setup({ prior: "2026-01-01", referrer: "https://www.google.co.in/?q=private" });
  tab.countFunnelVisit(new URLSearchParams());
  tab.countFunnelVisit(new URLSearchParams());
  assert.deepEqual(tab.calls.map(call => call.body), [{ event: "return_visit", source: "search" }]);
  assert.deepEqual([...tab.local.keys()], ["aspirova:last-visit-day"]);
});

test("DNT and GPC skip storage, event requests and the source attached to Apply pings", () => {
  for (const flags of [{ dnt: "1" }, { gpc: true }]) {
    const tab = setup({ ...flags, search: "?ref=code" });
    tab.countFunnelVisit(new URLSearchParams(tab.window.location.search));
    tab.countFunnel("save");
    assert.deepEqual(tab.calls, []);
    assert.equal(tab.local.size + tab.session.size, 0);
    assert.equal(tab.funnelSource(), undefined);
  }
});
