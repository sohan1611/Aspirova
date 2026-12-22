import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

const { freshnessText } = testModuleLoader({})("lib/freshness.ts");
const now = Date.parse("2026-11-26T12:00:00Z");
test("freshness tolerates missing and invalid data without inventing verification", () => {
  assert.equal(freshnessText({}, now), null);
  assert.equal(freshnessText({ last_verified_at: "bad" }, now), null);
  assert.equal(freshnessText({ freshness: "stale" }, now), "Last confirmation unknown.");
});
test("relative verification and stale age use successful evidence, including old ISR data", () => {
  const item = { last_verified_at: "2026-11-24T12:00:00Z", stale_after_hours: 168 };
  assert.equal(freshnessText(item, now), "Last confirmed 2 days ago.");
  assert.equal(freshnessText(item, now + 8 * 86_400_000), "Last confirmed 10 days ago. It may have closed.");
  assert.equal(freshnessText(item), "Last confirmed on 24 Nov 2026.");
});
test("old evergreen postings remain stale without inventing an old verification date", () => {
  assert.equal(freshnessText({ freshness: "stale", freshness_reason: "age",
    last_verified_at: "2026-11-26T12:00:00Z" }, now), "Last confirmed today. Old posting. Check the source.");
});
test("freshness DOM wraps within narrow cards and detail columns", () => {
  const load = testModuleLoader({ "@/lib/useHydrated": { useHydrated: () => false } });
  const Label = load("components/FreshnessLabel.tsx").default;
  const markup = renderToStaticMarkup(React.createElement(Label, { item: { freshness: "stale" } }));
  assert.match(markup, /Last confirmation unknown\./);
  assert.match(markup, /min-w-0 max-w-full/);
  assert.match(markup, /overflow-wrap:anywhere/);
});

test("unconfirmed rows warn while preserving when they were last confirmed", () => {
  const item = { last_verified_at: "2026-10-04T12:00:00Z", freshness: "unconfirmed",
    freshness_reason: "source_window", target_after_hours: 240, stale_after_hours: 1440 };
  assert.equal(freshnessText(item, now), "Last confirmed 53 days ago. It may have closed.");
  assert.equal(freshnessText(item), "Last confirmed on 4 Oct 2026. It may have closed.");
  assert.equal(freshnessText({ ...item, freshness: "fresh" }, now),
    "Last confirmed 53 days ago. It may have closed.");
});

test("feed card data keeps discovery and target hours across the server boundary", () => {
  const { opportunityCardData } = testModuleLoader({})("lib/opportunityCardData.ts");
  const item = {
    first_seen_at: "2026-10-02T12:00:00Z", last_verified_at: "2026-10-04T12:00:00Z",
    freshness: "unconfirmed", target_after_hours: 240, stale_after_hours: 1440,
  };
  assert.deepEqual({ ...opportunityCardData(item) }, item);
});
