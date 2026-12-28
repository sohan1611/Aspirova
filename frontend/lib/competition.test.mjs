import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { competitionDetails } = testModuleLoader()("lib/competition.ts");
// The rows come from another module realm, so compare them as plain data.
const details = (changes) => JSON.parse(JSON.stringify(competitionDetails({
  category: "hackathon", source: "unstop", is_remote: null, meta: {}, ...changes,
})));

test("every known fact becomes a row, in reading order", () => {
  assert.deepEqual(details({ meta: {
    prize_text: "₹75,000", mode: "online", team_min: 1, team_size: 4, register_count: 1234, eligibility: ["All"], is_paid: false,
    dates: "Jan 3 - 5", prizes: [{ rank: 1, cash: 50000, currency: "INR" }, { cash: 25000, currency: "INR" }],
  } }), [
    ["Prize pool", "₹75,000"],
    ["Prizes", "1st: ₹50,000 · ₹25,000"],
    ["Format", "Online"],
    ["Team size", "1–4 people"],
    ["Registered", "1,234"],
    ["Open to", "Open to all"],
    ["Entry", "Free"],
    ["Event dates", "Jan 3 - 5"],
  ]);
});

test("unknown facts are left out, and a single prize is not repeated", () => {
  assert.deepEqual(details({ meta: { prizes: [{ rank: 1, cash: 50000, currency: "INR" }], is_paid: "yes" } }), []);
  assert.deepEqual(details({ meta: null, is_remote: true }), [["Format", "Online"]]);
});

test("only hackathons, competitions and scholarships have event details", () => {
  const meta = { is_paid: true };
  for (const category of ["hackathon", "competition", "scholarship"]) {
    assert.deepEqual(details({ category, meta }), [["Entry", "Paid"]]);
  }
  for (const category of ["internship", "job", null]) assert.deepEqual(details({ category, meta }), []);
});
