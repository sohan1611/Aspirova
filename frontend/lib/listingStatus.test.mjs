import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { listingStatus, listingDateText, listingActionText } = testModuleLoader()("lib/listingStatus.ts");

const DAY = 86_400_000;
const YESTERDAY = new Date(Date.now() - DAY).toISOString();
const TOMORROW = new Date(Date.now() + DAY).toISOString();
const listing = (changes = {}) => ({
  category: "internship", status: "active", safety: null, is_stale: false,
  closed_at: null, deadline: null, deadline_confidence: "explicit",
  company: { name: "Example Co" }, posted_at: "2020-03-04T09:00:00Z", first_seen_at: "2020-03-05T09:00:00Z",
  ...changes,
});
const wording = (changes) => {
  const opportunity = listing(changes);
  return listingActionText(opportunity, listingStatus(opportunity), listingDateText(opportunity));
};

test("an open listing counts down to its deadline", () => {
  const status = listingStatus(listing({ deadline: TOMORROW }));
  assert.equal(status.closed, false);
  assert.equal(status.stale, false);
  assert.equal(status.applicationDeadline, TOMORROW);
});

test("a passed deadline closes a listing, and an estimated one says so", () => {
  const explicit = listingStatus(listing({ deadline: YESTERDAY }));
  assert.equal(explicit.closed, true);
  assert.equal(explicit.applicationDeadline, null);
  assert.equal(explicit.closedLabel, "Applications closed");
  const inferred = { deadline: YESTERDAY, deadline_confidence: "inferred" };
  assert.equal(listingStatus(listing(inferred)).closedLabel, "Applications may have closed");
  assert.equal(listingStatus(listing({ ...inferred, category: "hackathon" })).closedLabel, "Registrations may have closed");
  // The source confirmed the closure, so nothing is estimated any more.
  assert.equal(listingStatus(listing({ ...inferred, closed_at: YESTERDAY })).closedLabel, "Applications closed");
});

test("a category whose deadline does not close it stays open, without a countdown", () => {
  const status = listingStatus(listing({ category: "fellowship", deadline: YESTERDAY }));
  assert.equal(status.closed, false);
  assert.equal(status.applicationDeadline, null);
});

test("withdrawn, expired and reported listings are closed, never stale", () => {
  for (const changes of [{ status: "withdrawn" }, { status: "expired" }, { safety: { kind: "scam" } }]) {
    const status = listingStatus(listing({ ...changes, is_stale: true, freshness: "stale" }));
    assert.equal(status.closed, true);
    assert.equal(status.stale, false);
    assert.equal(status.withdrawn, changes.status !== "expired");
  }
});

test("age and failed checks both make an open listing stale, with different labels", () => {
  const old = listingStatus(listing({ is_stale: true }));
  assert.deepEqual([old.stale, old.staleLabel], [true, "Applications may have closed"]);
  const unverified = listingStatus(listing({ freshness: "stale" }));
  assert.deepEqual([unverified.stale, unverified.staleLabel], [true, "Check the source"]);
});

test("dates name what the source gave, and leave out what is missing or impossible", () => {
  const dates = listingDateText(listing({ posted_at_kind: "updated", last_verified_at: "2020-04-06T09:00:00Z" }));
  assert.equal(dates.posted, "Updated 4 Mar 2020");
  assert.equal(dates.firstFound, "Aspirova first found this listing on 5 Mar 2020");
  assert.equal(dates.confirmation, "Seen open at its source on 6 Apr 2020.");
  for (const value of [null, "not a date", "1970-01-01T00:00:00Z"]) {
    const { posted, confirmation } = listingDateText(listing({ posted_at: value, last_verified_at: value }));
    assert.deepEqual([posted, confirmation], [null, null]);
  }
});

test("the caption follows the state: withdrawn, closed, stale, then open", () => {
  assert.match(wording({ status: "withdrawn", closed_at: YESTERDAY }).caption, /^Review the safety warning/);
  assert.match(wording({ closed_at: YESTERDAY }).caption, /^The source listing appears to be closed\. /);
  assert.match(wording({ status: "expired" }).caption, /^The source listing appears to be closed\. /);
  assert.match(wording({ deadline: YESTERDAY }).caption, /^This deadline has passed\. /);
  assert.match(wording({ deadline: YESTERDAY, deadline_confidence: "unknown" }).caption, /^This estimated deadline may be wrong\. /);
  assert.match(wording({ freshness: "stale" }).caption, /so you can check whether it is still open/);
  assert.match(wording().caption, /^Opens the original listing\. /);
});

test("the text for a deadline passing on an open page is ready beforehand", () => {
  const opportunity = listing({ deadline: TOMORROW, deadline_confidence: "inferred" });
  assert.equal(listingStatus(opportunity).expiryLabel, "Applications may have closed");
  assert.match(wording(opportunity).expiryCaption, /^This estimated deadline may be wrong\. /);
});

test("an old listing states its age from the posting date, or from when it was first found", () => {
  assert.match(wording({ is_stale: true }).staleCaption, /^Posted 4 Mar 2020, over 10 months ago\. /);
  assert.match(wording({ is_stale: true, posted_at: null }).staleCaption, /^Aspirova first found this listing on 5 Mar 2020, over 10 months ago\. /);
  assert.doesNotMatch(wording({ freshness: "stale" }).staleCaption, /months ago/);
});

test("buttons name the destination", () => {
  const { applyLabel, verifyLabel } = wording({ destination: { kind: "event_platform", host: "devpost.com", label: "Devpost" } });
  assert.deepEqual([applyLabel, verifyLabel], ["Apply on Devpost →", "Verify on Devpost →"]);
});
