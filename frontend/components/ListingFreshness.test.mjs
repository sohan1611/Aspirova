import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

const now = "2026-12-04T12:00:00Z";
class TestDate extends Date {
  static now() { return Date.parse(now); }
}

function render(postedAt, postedAtKind, hydrated = true) {
  const load = testModuleLoader({
    react: { ...React, useDeferredValue: value => value },
    "@/lib/useHydrated": { useHydrated: () => hydrated },
    "@/components/ui/badge": { Badge: ({ children }) => React.createElement("b", null, children) },
  }, { Date: TestDate });
  const ListingFreshness = load("components/ListingFreshness.tsx").default;
  return renderToStaticMarkup(React.createElement(ListingFreshness, {
    postedAt, postedAtKind, firstSeenAt: "2026-12-03T12:00:00Z",
  }));
}

test("an old listing edited today is Updated without New", () => {
  const markup = render(now, "updated");
  assert.match(markup, />Updated today<\/time>/);
  // Discovery matters on a card only when the source gives no date.
  assert.doesNotMatch(markup, /First found/);
  assert.doesNotMatch(markup, />New</);
});

test("a future date outside the clock-skew allowance is absolute without New", () => {
  const markup = render("2026-12-04T13:00:01Z", "published");
  assert.match(markup, />Posted 4 Dec(?: 2026)?<\/time>/);
  assert.doesNotMatch(markup, /today|>New</);
});

test("an invalid date shows unknown and keeps first discovery separate", () => {
  const markup = render("not-a-date", "published");
  assert.match(markup, /dateTime="2026-12-03T12:00:00Z"/i);
  assert.match(markup, /Posted date unknown/);
  assert.match(markup, />First found 3 Dec(?: 2026)?<\/time>/);
  assert.doesNotMatch(markup, /today|not-a-date|>New</);
});

test("a three-day-old post shows New once hydrated", () => {
  for (const kind of ["published", null]) {
    const markup = render("2026-12-01T12:00:00Z", kind);
    assert.match(markup, />Posted 3d ago<\/time>/);
    assert.match(markup, />New</);
  }
  assert.doesNotMatch(render("2026-12-01T12:00:00Z", "published", false), /ago|>New</);
});
