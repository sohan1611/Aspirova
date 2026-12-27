import assert from "node:assert/strict";
import test from "node:test";
import { createFeed, dayParts, groupByMonth, setTaskDone, undatedReason } from "./careerCalendar.ts";
import { countEnabledNotifications, isNotificationEnabled } from "./notificationPrefs.ts";

test("an official day keeps its own date in every viewer's zone", () => {
  assert.deepEqual(dayParts("2027-01-01"), { weekday: "Fri", day: "1", month: "Jan", long: "Friday, 1 January 2027" });
});

test("entries group by month in order", () => {
  const groups = groupByMonth([{ date: "2026-12-30" }, { date: "2027-01-01" }, { date: "2027-01-31" }]);
  assert.deepEqual(groups.map((group) => [group.month, group.items.length]), [["2026-12", 1], ["2027-01", 2]]);
});

test("an unconfirmed date never names a day", () => {
  for (const reason of ["estimate", "month", "rolling", "not_announced", "no_deadline"]) {
    for (const month of ["2027-02", null]) {
      const text = undatedReason({ reason, month });
      assert.ok(text);
      assert.doesNotMatch(text, /\b\d{1,2} \w+ \d{4}/);
    }
  }
  assert.match(undatedReason({ kind: "listing", reason: "estimate", month: "2027-02" }), /doesn't confirm/);
  assert.match(undatedReason({ kind: "programme", reason: "estimate", month: "2027-02" }), /February 2027.*Not official/);
});

test("career reminders are opt-in while the other emails stay on by default", () => {
  const account = { notification_prefs: {}, plan: { features: { weekly_report: true } } };
  assert.equal(isNotificationEnabled("career_reminders", account), false);
  assert.equal(isNotificationEnabled("closing_soon", account), true);
  assert.equal(countEnabledNotifications(account), 4);
  account.notification_prefs.career_reminders = true;
  assert.equal(countEnabledNotifications(account), 5);
});

test("marking a dated task done uses the source key only for source tasks", async (context) => {
  const calls = [];
  context.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([new URL(url).pathname, options.method, JSON.parse(options.body)]);
    return Response.json({ done: true });
  });
  const entry = { programme_slug: "fellowship", edition_year: 2027, task_id: 42 };
  await setTaskDone({ ...entry, source_key: "check-eligibility" }, true, "reader");
  await setTaskDone({ ...entry, source_key: null }, true, "reader");
  assert.deepEqual(calls, [
    ["/career-calendar/programmes/fellowship/2027/check-eligibility", "PUT", { done: true }],
    ["/career-calendar/tasks/42", "PATCH", { done: true }],
  ]);
});

test("a replacement identifies the link the reader confirmed", async (context) => {
  const createdAt = "2026-12-23T01:02:03.123456Z";
  const requests = [];
  context.mock.method(globalThis, "fetch", async (_url, options) => {
    requests.push(options.body);
    return Response.json({ created_at: createdAt, url: "calendar-link" });
  });
  await createFeed("reader", null);
  await createFeed("reader", createdAt);
  assert.deepEqual(requests, [undefined, JSON.stringify({ created_at: createdAt })]);
});
