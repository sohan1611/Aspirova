import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("cached Apply markup switches to Closed using the browser clock", () => {
  const deadline = "2026-12-04T12:00:00Z";
  let now = Date.parse(deadline) - 1;
  let hydrated = false;
  class BrowserDate extends Date {
    static now() { return now; }
  }
  const load = testModuleLoader({
    react: {
      useCallback: fn => fn,
      useSyncExternalStore: (_subscribe, client, server) => hydrated ? client() : server(),
    },
  }, { Date: BrowserDate });
  const DeadlineSwitch = load("components/DeadlineSwitch.tsx").default;
  const element = React.createElement(DeadlineSwitch, { deadline, expired: "Closed" },
    React.createElement("a", { href: "https://example.test/apply" }, "Apply"));
  assert.match(renderToStaticMarkup(element), /Apply/);
  now = Date.parse(deadline);
  assert.match(renderToStaticMarkup(element), /Apply/);
  hydrated = true;
  assert.equal(renderToStaticMarkup(element), "Closed");
  assert.equal(load("lib/deadline.ts").deadlineRevalidateSeconds(deadline, 604800, now - 1), 601);
});
