// Run against a local dev server with Chrome and the Node playwright package available.
// BASE_URL=http://localhost:3120 node scripts/check-apply-gate.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { setTimeout as delay } from "node:timers/promises";

const baseUrl = new URL(process.env.BASE_URL || "http://localhost:3120");
const apiUrl = "https://aspirova-api.onrender.com";
const timeout = 60_000;
let browser;

async function check(label, run) {
  try {
    await run();
    console.log(`PASS ${label}`);
  } catch (error) {
    console.error(`FAIL ${label}: ${error.message}`);
    process.exitCode = 1;
  }
}

async function withGuestPage(run) {
  const context = await browser.newContext({ serviceWorkers: "block" });
  try {
    await context.route("**/*", async (route) => {
      const request = route.request();
      if (request.isNavigationRequest() && new URL(request.url()).origin !== baseUrl.origin) {
        // Let the new tab open without making a request to the original source.
        await route.fulfill({ contentType: "text/html", body: "Application destination" });
      } else if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) {
        // Block analytics and other writes from the browser.
        await route.abort();
      } else {
        await route.continue();
      }
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15_000);
    page.setDefaultNavigationTimeout(timeout);
    await run(page, context);
  } finally {
    await context.close();
  }
}

async function visit(page, path) {
  const response = await page.goto(new URL(path, baseUrl).href, { waitUntil: "domcontentloaded" });
  assert.equal(response?.status(), 200, `GET ${path} must return 200`);
}

function listingApply(page) {
  return page.getByRole("region", { name: "Application actions" }).locator('a[target="_blank"][href]:not([href*="wa.me"])');
}

function signInDialog(page) {
  return page.getByRole("dialog", { name: "Sign in to apply", exact: true });
}

async function waitForGate(page) {
  await page.waitForFunction(() => window.__aspirovaApplyGateReady === true);
}

async function withNoPopup(context, run) {
  const opened = [];
  const onPage = (page) => opened.push(page);
  context.on("page", onPage);
  try {
    await run();
    // Give Chrome time to deliver the new-page event after the mouse action.
    await delay(500);
    assert.equal(opened.length, 0, "the application click opened a new page");
  } finally {
    context.off("page", onPage);
  }
}

async function checkEarlyClick(page, context, path) {
  let delayedChunks = 0;
  await context.route("**/_next/static/chunks/**/*.js*", async (route) => {
    delayedChunks += 1;
    await delay(3_000);
    await route.continue();
  });

  await visit(page, path);
  const link = listingApply(page);
  await link.waitFor({ state: "visible" });
  assert.equal(await page.evaluate(() => window.__aspirovaApplyGateReady === true), false,
    "the link already hydrated before the early click");
  const gateId = await link.getAttribute("data-apply-gate");
  assert.ok(gateId, "the server-rendered link is missing its gate ID");
  await withNoPopup(context, async () => {
    await link.click({ force: true });
    assert.equal(await page.evaluate(() => window.__aspirovaPendingApply), gateId,
      "the head script did not queue the early click");
  });
  assert.ok(delayedChunks > 0, "no Next.js chunks were delayed");
  await waitForGate(page);
  await signInDialog(page).getByRole("textbox", { name: "Email" }).waitFor();
  assert.equal(await page.evaluate(() => window.__aspirovaPendingApply), undefined);
}

async function checkHydratedClicks(page, context, path) {
  await visit(page, path);
  await waitForGate(page);
  await withNoPopup(context, async () => {
    await listingApply(page).click();
    await signInDialog(page).getByRole("textbox", { name: "Email" }).waitFor();
  });
  await signInDialog(page).getByRole("button", { name: "Close", exact: true }).click();
  await signInDialog(page).waitFor({ state: "hidden" });
  await withNoPopup(context, async () => {
    await listingApply(page).click({ button: "middle" });
    await signInDialog(page).waitFor();
  });
}

async function checkExpiredToken(page, context, path) {
  await context.addInitScript(() => {
    const fakeKey = "sb-localhost-auth-token";
    const fakeSession = JSON.stringify({
      access_token: "expired-test-token", refresh_token: "expired-test-refresh-token",
      expires_at: 1, token_type: "bearer", user: { id: "test-user" },
    });
    localStorage.setItem(fakeKey, fakeSession);
    // Seed the configured project's storage key, including when it differs on local dev.
    const getItem = Storage.prototype.getItem;
    let seededProjectKey = false;
    Storage.prototype.getItem = function (key) {
      if (this === localStorage && !seededProjectKey && key !== fakeKey && /^sb-.+-auth-token$/.test(key)) {
        localStorage.setItem(key, fakeSession);
        seededProjectKey = true;
      }
      return getItem.call(this, key);
    };
  });
  const stalled = Promise.withResolvers();
  await context.route("**/auth/v1/**", async (route) => {
    await stalled.promise;
    await route.abort("internetdisconnected");
  });
  try {
    const refresh = page.waitForRequest((request) => {
      const url = new URL(request.url());
      return url.pathname.endsWith("/auth/v1/token") && url.searchParams.get("grant_type") === "refresh_token";
    }, { timeout });
    await Promise.all([visit(page, path), refresh]);
    await waitForGate(page);
    assert.equal(await page.locator("html").getAttribute("data-auth-pending"), "",
      "the expired token did not leave auth pending before the click");
    await withNoPopup(context, async () => {
      await listingApply(page).click();
      await signInDialog(page).getByText("Checking your sign-in status…").waitFor();
    });
  } finally {
    stalled.resolve();
  }
}

async function checkProgrammeLink(page, context, path, container, name = /^Apply now\b/) {
  await visit(page, path);
  await waitForGate(page);
  const link = page.locator(container).locator("a[data-apply-gate]:visible").filter({ hasText: name }).first();
  await withNoPopup(context, async () => {
    await link.click();
    await signInDialog(page).getByText("It's free and takes a few seconds. We'll bring you straight back here.").waitFor({ timeout: 45_000 });
  });
}

async function checkClosedListing(page, context) {
  const response = await context.request.get(`${apiUrl}/feed?status=closed&limit=1`, { timeout });
  assert.ok(response.ok(), `closed feed returned ${response.status()}`);
  const { items } = await response.json();
  assert.ok(items[0]?.slug, "the API returned no closed listing");
  await visit(page, `/opportunity/${encodeURIComponent(items[0].slug)}`);
  const link = listingApply(page);
  const destination = await link.getAttribute("href");
  assert.ok(destination, "the closed listing is missing its source href");
  assert.equal(await link.getAttribute("data-apply-gate"), null);
  const [popup] = await Promise.all([context.waitForEvent("page", { timeout: 15_000 }), link.click()]);
  await popup.waitForURL(new URL(destination).href);
}

try {
  const { chromium } = createRequire(import.meta.url)("playwright");
  browser = await chromium.launch({ channel: "chrome" });
  let openPath;
  await withGuestPage(async (page) => {
    await visit(page, "/internships");
    openPath = await page.locator('main a[href^="/opportunity/"][aria-label]').first().getAttribute("href");
    assert.ok(openPath, "need an open internship to check Apply");
  });
  await check("(a) early listing click queues the sign-in dialog", () =>
    withGuestPage((page, context) => checkEarlyClick(page, context, openPath)));
  await check("(b) hydrated listing left and middle clicks open no popup", () =>
    withGuestPage((page, context) => checkHydratedClicks(page, context, openPath)));
  await check("(c) expired token with Supabase unreachable opens no popup", () =>
    withGuestPage((page, context) => checkExpiredToken(page, context, openPath)));
  await check("(d) programme card Apply now opens the sign-in dialog", () =>
    withGuestPage((page, context) => checkProgrammeLink(page, context, "/programmes?status=open&view=browse", "main article")));
  await check("(d) a visible calendar official link opens the sign-in dialog", () =>
    withGuestPage((page, context) => checkProgrammeLink(page, context, "/calendar", "main", /\S/)));
  await check("(e) closed listing source opens a new page", () => withGuestPage(checkClosedListing));
} catch (error) {
  console.error(`FAIL setup: ${error.message}`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
