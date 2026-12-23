import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { buildIcs, deadlineTimeLabel, googleCalendarUrl } = testModuleLoader({}, { TextEncoder })("lib/calendar.ts");
const event = { slug: "research-2027-0", title: "Research programme", url: "https://example.edu/apply", estimated: false };
const dates = (value) => new URL(googleCalendarUrl(value)).searchParams.get("dates");

test("minute precision exports a timed UTC event with a stable edition UID", () => {
  const deadline = { ...event, precision: "minute", deadline: "2027-01-15T17:00:00+05:30", timezone: "Asia/Kolkata" };
  const ics = buildIcs(deadline);
  assert.match(ics, /DTSTART:20270115T110000Z\r\nDTEND:20270115T113000Z\r\n/);
  assert.match(ics, /UID:research-2027-0@aspirova\.org\r\nDTSTAMP:\d{8}T\d{6}Z\r\n/);
  assert.equal(dates(deadline), "20270115T110000Z/20270115T113000Z");
  assert.equal(deadlineTimeLabel(deadline.deadline, deadline.timezone), "17:00 IST");
});

test("date-only precision exports the official day and an exclusive next-day end", () => {
  const deadline = { ...event, precision: "day", deadline: "2027-02-01T07:59:59.999Z", timezone: "America/Los_Angeles" };
  const ics = buildIcs(deadline);
  assert.match(ics, /DTSTART;VALUE=DATE:20270131\r\nDTEND;VALUE=DATE:20270201\r\n/);
  assert.match(ics, /DESCRIPTION:Check the official cutoff time on the source page/);
  assert.equal(dates(deadline), "20270131/20270201");
});

test("month estimates export a tentative reminder and unknown dates have no event", () => {
  for (const precision of ["month"]) {
    const reminder = { ...event, precision, deadline: "2027-03-31T18:29:59Z", timezone: "Asia/Kolkata" };
    assert.equal(dates(reminder), "20270301/20270302");
    assert.match(buildIcs(reminder), /SUMMARY:Check: Research programme expected deadline \(tentative\)\r\n/);
  }
  assert.equal(googleCalendarUrl({ ...event, precision: "unknown", deadline: "2027-03-01T15:00:00Z" }), null);
  assert.equal(buildIcs({ ...event, precision: "unknown", deadline: "" }), null);
});

test("Pacific summer and winter cutoffs keep their UTC instants and official labels", () => {
  for (const [deadline, label, expected] of [
    ["2027-03-21T06:59:00Z", "23:59 PDT", "20270321T062900Z/20270321T065900Z"],
    ["2027-01-21T07:59:00Z", "23:59 PST", "20270121T072900Z/20270121T075900Z"],
  ]) {
    const timezone = "America/Los_Angeles";
    assert.equal(deadlineTimeLabel(deadline, timezone), label);
    assert.equal(dates({ ...event, deadline, timezone, precision: "minute" }), expected);
  }
});

test("iCalendar folds by UTF-8 octets and escapes text", () => {
  const ics = buildIcs({ ...event, precision: "day", deadline: "2027-02-10T18:29:59Z", title: "é".repeat(40) + ", labs; tools" });
  assert.ok(ics.endsWith("\r\n"));
  for (const line of ics.split("\r\n")) assert.ok(Buffer.byteLength(line) <= 75);
  assert.match(ics.replaceAll("\r\n ", ""), /SUMMARY:Deadline: é{40}\\, labs\\; tools\r\n/);
});

test("date-only and exact midnight exports preserve calendar days, DST and source zone", () => {
  for (const [zone, localDay, end, midnight, cutoff] of [
    ["Asia/Kolkata", "20270314", "20270315", "2027-03-14T00:00:00+05:30", "20270313T183000Z"],
    ["America/New_York", "20270314", "20270315", "2027-03-14T00:00:00-05:00", "20270314T050000Z"],
    ["Europe/Zurich", "20270328", "20270329", "2027-03-28T00:00:00+01:00", "20270327T230000Z"],
  ]) {
    const dayEvent = { ...event, precision: "day", deadline: midnight, timezone: zone };
    assert.equal(dates(dayEvent), localDay + "/" + end);
    assert.ok(buildIcs(dayEvent).includes("DTEND;VALUE=DATE:" + end));
    const exact = { ...dayEvent, precision: "minute" };
    const google = new URL(googleCalendarUrl(exact)).searchParams;
    assert.equal(google.get("ctz"), zone);
    assert.ok(google.get("dates").endsWith("/" + cutoff));
    assert.ok(buildIcs(exact).includes("X-WR-TIMEZONE:" + zone));
    assert.ok(buildIcs(exact).includes("DTEND:" + cutoff));
  }
});

test("a literal date does not move to the previous day in a western source zone", () => {
  const deadline = { ...event, precision: "day", deadline: "2027-03-14", timezone: "America/New_York" };
  assert.equal(dates(deadline), "20270314/20270315");
  assert.ok(buildIcs(deadline).includes("DTEND;VALUE=DATE:20270315"));
});
