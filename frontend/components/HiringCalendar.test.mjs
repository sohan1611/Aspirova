import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { renderToString } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("cached calendar date text survives an IST midnight and different browser time zones", (t) => {
  const initialNow = Date.parse("2026-12-07T23:30:00+05:30");
  let systemNow = initialNow;
  class SystemDate extends Date {
    constructor(...args) {
      if (args.length) super(...args);
      else super(systemNow);
    }
    static now() { return systemNow; }
  }
  const originalZone = process.env.TZ;
  t.after(() => {
    if (originalZone === undefined) delete process.env.TZ;
    else process.env.TZ = originalZone;
  });

  const load = testModuleLoader({
    "next/navigation": { useRouter: () => ({ refresh() {} }) },
    "@/components/calendar/ProgrammeWatches": { ProgrammeWatchSummary: () => null },
    "./ProgrammeWatches": { ProgrammeWatchButton: () => null },
  }, { Date: SystemDate });
  const { default: HiringCalendar } = load("components/HiringCalendar.tsx");
  const { parseCalendarParams, todayIST } = load("lib/hiringCalendar.ts");
  const initialQuery = parseCalendarParams(new URLSearchParams(), todayIST(new Date(initialNow)));
  const item = {
    id: "test:2027:0", is_open_now: true, verified_at: null,
    programme: {
      slug: "test", name: "Test programme", organiser: "Test organiser", category: "research_internship",
      category_label: "Research", url: "https://example.org/apply",
    },
    edition: {
      year: 2027, status: "open", status_label: "Open", basis: "official",
      opens_at: "2026-12-07T00:00:00+05:30", opens_precision: "day",
      closes_at: "2026-12-08T23:59:00+09:00", closes_precision: "minute", closes_timezone: "Asia/Tokyo",
    },
    metadata: { deadline_rolling: false },
  };
  const initialData = {
    from: initialQuery.from, to: initialQuery.to, items: [item], rolling: [], months: [],
    last_source_check_on: "2026-12-07",
    loadedAt: initialNow - 7 * 3_600_000, expiresAt: initialNow - 3_600_000,
  };
  const element = React.createElement(HiringCalendar, { initialQuery, initialData, initialNow });
  process.env.TZ = "UTC";
  const serverHtml = renderToString(element);
  assert.match(serverHtml, / · (?:<!-- -->)?today/);
  assert.doesNotMatch(serverHtml, /couldn.t be refreshed|refresh is overdue/);
  assert.doesNotMatch(serverHtml, /your time:/);

  systemNow = Date.parse("2026-12-08T07:30:00+05:30");
  for (const zone of ["UTC", "America/Los_Angeles", "Europe/London"]) {
    process.env.TZ = zone;
    assert.equal(renderToString(element), serverHtml, zone);
  }
});
