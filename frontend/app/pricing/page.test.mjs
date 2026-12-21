import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../../scripts/test-module.mjs";

const plans = JSON.parse(readFileSync(new URL("../../lib/planCatalogFallback.json", import.meta.url), "utf8"));
const content = ({ children }) => children;
const empty = () => null;

async function renderPricing(getPlans, paymentsEnabled = "true") {
  const load = testModuleLoader({
    "next/link": { default: content, __esModule: true },
    "next/script": { default: () => "Checkout script", __esModule: true },
    "@/lib/api": { getPlans },
    "@/lib/planCatalogFallback.json": plans,
    "@/lib/country": { useCurrency: () => ({ currency: "INR", hydrated: true }) },
    "@/lib/useSession": { useSession: () => null },
    "@/components/ui/badge": { Badge: content },
    "@/components/ui/card": {
      Card: content, CardContent: content, CardFooter: content, CardHeader: content, CardTitle: content,
    },
    "@/components/ui/dialog": { Dialog: empty },
    "@/components/ui/skeleton": { Skeleton: empty },
    "./SubscribeButton": { default: () => "Subscribe", __esModule: true },
    "./WaitlistForm": { default: () => "Join waitlist", __esModule: true },
  }, { process: { env: { NEXT_PUBLIC_PAYMENTS_ENABLED: paymentsEnabled } } });

  return renderToStaticMarkup(await load("app/pricing/page.tsx").default());
}

test("fallback renders price information and disabled checkout even when payments are enabled", async () => {
  const html = await renderPricing(async () => { throw new Error("API unavailable"); });

  assert.match(html, /₹499/);
  // Pro is the only paid plan on sale (BILL-07), so exactly one checkout button is disabled.
  assert.equal(
    [...html.matchAll(/<button[^>]* disabled[^>]*>Checkout is temporarily unavailable/g)].length,
    1,
  );
  assert.doesNotMatch(html, /Pro Lite/);
  assert.doesNotMatch(html, /Checkout script|Subscribe|Join waitlist/);
});

test("live pricing preserves checkout and advertises current benefits", async () => {
  const html = await renderPricing(async () => plans);

  assert.match(html, /Checkout script/);
  assert.match(html, /Subscribe/);
  assert.match(html, /Company alerts after each daily crawl/);
  assert.match(html, /Up to one company-alert email a day/);
  assert.doesNotMatch(html, /temporarily unavailable|instant alerts|Copilot|AI matching/i);
});
