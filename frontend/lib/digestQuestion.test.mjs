// node --test lib/digestQuestion.test.mjs
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

const store = new Map();
let broken = false;
const localStorage = {
  getItem(key) { if (broken) throw new Error("blocked"); return store.get(key) ?? null; },
  setItem(key, value) { if (broken) throw new Error("blocked"); store.set(key, value); },
};
const load = testModuleLoader({
  "@/components/ui/button": { Button: ({ children, ...props }) => {
    delete props.variant; delete props.size;
    return React.createElement("button", props, children);
  } },
  "@/lib/api": {},
}, { window: { localStorage } });
const question = load("lib/digestQuestion.ts");
const prefs = load("lib/notificationPrefs.ts");
const { DigestQuestionContent } = load("components/DigestQuestionCard.tsx");

const account = (digest_choice, notification_prefs = {}) => ({ plan: { features: {} }, notification_prefs, digest_choice });
const FRESH = { answer: null, receiving: false, answer_by: null };
const EXISTING = { answer: null, receiving: true, answer_by: "2027-01-22" };

beforeEach(() => { store.clear(); broken = false; });

test("an answered reader is never asked again on this device", () => {
  assert.equal(question.mayAskAboutDigest("a"), true);
  question.rememberDigestAnswered("a");
  assert.equal(question.mayAskAboutDigest("a"), false);
  assert.equal(question.mayAskAboutDigest("b"), true);
});

test("asking later waits a week", () => {
  question.snoozeDigestQuestion("a", 1000);
  assert.equal(question.mayAskAboutDigest("a", 1000 + question.SNOOZE_MS - 1), false);
  assert.equal(question.mayAskAboutDigest("a", 1000 + question.SNOOZE_MS), true);
});

test("without storage the question stays away instead of returning on every page", () => {
  broken = true;
  assert.equal(question.mayAskAboutDigest("a"), false);
  assert.doesNotThrow(() => question.rememberDigestAnswered("a"));
});

test("the question never shows over account settings or password reset", () => {
  for (const path of ["/account", "/account/billing", "/reset-password"]) assert.equal(question.isQuietPath(path), true);
  for (const path of ["/", "/jobs", "/accounting-jobs"]) assert.equal(question.isQuietPath(path), false);
});

test("only a reader who never answered is asked, and an older API asks nobody", () => {
  assert.equal(question.needsDigestAnswer(account(FRESH)), true);
  assert.equal(question.needsDigestAnswer(account(EXISTING)), true);
  assert.equal(question.needsDigestAnswer(account({ ...FRESH, answer: false })), false);
  assert.equal(question.needsDigestAnswer(account(undefined)), false);
});

test("the settings switch shows what is really sent", () => {
  const on = (choice, saved) => prefs.isNotificationEnabled("daily_digest", account(choice, saved));
  assert.equal(on(FRESH), false);
  assert.equal(on(EXISTING), true);
  assert.equal(on(undefined), true);
  // The switch moves before the server replies, so a saved answer wins.
  assert.equal(on(FRESH, { daily_digest: true }), true);
  assert.equal(on(EXISTING, { daily_digest: false }), false);
  assert.equal(prefs.isNotificationEnabled("closing_soon", account(FRESH)), true);
});

test("new and existing readers see the question that fits them", () => {
  const render = (choice) => renderToStaticMarkup(React.createElement(DigestQuestionContent, {
    account: account(choice), saving: false, onAnswer() {}, onLater() {},
  }));
  const fresh = render(FRESH);
  assert.match(fresh, /Email me new opportunities\?/);
  assert.match(fresh, /Yes, email me/);
  assert.match(fresh, /No thanks/);
  assert.match(fresh, /aria-label="Ask me later"/);
  const existing = render(EXISTING);
  assert.match(existing, /Yours will stop after 22 January unless you say yes\./);
  assert.match(existing, /Yes, keep it/);
  assert.match(existing, /No, stop it/);
});
