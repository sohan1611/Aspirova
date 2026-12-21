import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { deadlineTone, deadlineToneForDays } = testModuleLoader({})("lib/deadlineTone.ts");

// Local wall-clock timestamps keep these runnable in any visitor time zone.
const EXAMPLES = [
  { label: "today", deadlineIso: "2026-11-06T18:00:00", now: "2026-11-06T12:00:00", expected: "imminent" },
  { label: "tomorrow", deadlineIso: "2026-11-07T18:00:00", now: "2026-11-06T12:00:00", expected: "imminent" },
  { label: "2 days", deadlineIso: "2026-11-08T18:00:00", now: "2026-11-06T12:00:00", expected: "near" },
  { label: "7 days", deadlineIso: "2026-11-13T18:00:00", now: "2026-11-06T12:00:00", expected: "near" },
  { label: "8 days", deadlineIso: "2026-11-14T18:00:00", now: "2026-11-06T12:00:00", expected: "far" },
  { label: "yesterday", deadlineIso: "2026-11-05T18:00:00", now: "2026-11-06T12:00:00", expected: null },
];

for (const { label, deadlineIso, now, expected } of EXAMPLES) {
  test(`deadline tone: ${label}`, () => {
    assert.equal(deadlineTone(deadlineIso, new Date(now)), expected);
  });
}

test("invalid dates have no tone", () => {
  assert.equal(deadlineTone("not a date", new Date("2026-11-06T12:00:00")), null);
  assert.equal(deadlineTone("2026-11-07T18:00:00", new Date("bad")), null);
});

test("day thresholds: 0-1 imminent, 2-7 near, 8+ far, past none", () => {
  assert.deepEqual([-1, 0, 1, 2, 7, 8].map(deadlineToneForDays), [null, "imminent", "imminent", "near", "near", "far"]);
});
