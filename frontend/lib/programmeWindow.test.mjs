import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { programmeWindow } = testModuleLoader({})("lib/programmeWindow.ts");

// Expected outputs are literal, so reviewers can compare them against the pure function.
const EXAMPLES = [
  { typical_window: "applications usually open in January or February", expected: { kind: "typical", segments: [[1, 2]], label: "Usually January to February" } },
  { typical_window: "applications usually open in the early part of the year for a summer internship", expected: { kind: "typical", segments: [[1, 3]], label: "Usually January to March" } },
  { typical_window: "applications usually open in the winter for a summer placement", expected: { kind: "typical", segments: [[12, 12], [1, 2]], label: "Usually December to February" } },
  { typical_window: "applications usually open around the turn of the year for a forum held in the autumn", expected: { kind: "typical", segments: [[12, 12], [1, 1]], label: "Usually December to January" } },
  { typical_window: "applications usually open late in the year for fellowships in the following calendar year", expected: { kind: "typical", segments: [[10, 12]], label: "Usually October to December" } },
  { typical_window: "applications usually open in autumn for the following year's internships", expected: { kind: "typical", segments: [[9, 11]], label: "Usually September to November" } },
  { typical_window: "registration and the qualification round usually fall in the second half of the year", expected: { kind: "typical", segments: [[7, 12]], label: "Usually July to December" } },
  { typical_window: "applications usually open in the middle of the year for a cohort starting later that year", expected: { kind: "typical", segments: [[5, 7]], label: "Usually May to July" } },
  { typical_window: "applications usually open before the May-July summer period", expected: null },
  { typical_window: "fellowship work takes place during the July-August summer period", expected: null },
  { typical_window: "registration opens in the autumn with rounds running into the following year", expected: { kind: "typical", segments: [[9, 11]], label: "Usually September to November" } },
  { typical_window: "openings are posted through the year, with many internships running over the summer", expected: null },
  { typical_window: "annual programme timeline varies by year", expected: null },
  { typical_window: "applications usually close early in the year for the summer programme", expected: { kind: "typical", segments: [[1, 3]], label: "Usually January to March" } },
];

for (const { typical_window, expected } of EXAMPLES) {
  test(`typical window: ${typical_window}`, () => {
    const actual = programmeWindow({ current_edition: null, typical_window });
    assert.deepEqual(actual === null ? null : JSON.parse(JSON.stringify(actual)), expected);
  });
}

// Production stores an opening day as midnight in India, which is the evening before in UTC.
test("an opening day keeps its own date and month", () => {
  const edition = (opens_at, status) => ({ current_edition: { opens_at, closes_at: "2027-01-24T18:29:59.999999Z", status }, typical_window: null });
  const now = new Date("2026-11-20T00:00:00Z");
  assert.equal(programmeWindow(edition("2026-12-01T18:30:00Z", "announced"), now).label, "Opens 2 Dec");
  assert.deepEqual(JSON.parse(JSON.stringify(programmeWindow(edition("2026-12-31T18:30:00Z", "announced"), now).segments)), [[1, 1]]);
  const { getProgrammeStatusDisplay } = testModuleLoader({})("lib/programmes.ts");
  assert.equal(getProgrammeStatusDisplay(edition("2026-12-01T18:30:00Z", "announced").current_edition, null, now).text, "Opens 2 Dec");
});
