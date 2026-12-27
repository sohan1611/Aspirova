import type { CollectionSlug } from "./collectionSlugs";

type FunnelEvent = "landing" | "gate" | "signup" | "source_click" | "save" | "watch" | "waitlist" | "return_visit" | "collection_visit";

const CAMPAIGN_SOURCES = ["linkedin", "instagram", "whatsapp", "telegram", "reddit", "email", "github"] as const;
type FunnelSource = (typeof CAMPAIGN_SOURCES)[number] | "direct" | "search" | "other" | "referral";
const SESSION_SOURCE = "aspirova:funnel-source";
const LAST_VISIT_DAY = "aspirova:last-visit-day";
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function isCampaignSource(source: string): source is (typeof CAMPAIGN_SOURCES)[number] {
  return CAMPAIGN_SOURCES.some(label => label === source);
}

export function trackingAllowed(): boolean {
  if (typeof window === "undefined" || typeof navigator === "undefined") return false;
  const browser = navigator as Navigator & { globalPrivacyControl?: boolean };
  return browser.doNotTrack !== "1" && browser.doNotTrack !== "yes" &&
    !browser.globalPrivacyControl && (window as Window & { doNotTrack?: string }).doNotTrack !== "1";
}

function landingSource(params: URLSearchParams): FunnelSource | undefined {
  if (params.has("ref")) return "referral";
  if (!params.has("utm_source")) {
    return [...params.keys()].some(key => key.startsWith("utm_")) ? "other" : undefined;
  }
  const label = (params.get("utm_source") ?? "").slice(0, 32).trim().toLowerCase();
  if (isCampaignSource(label)) return label;
  return ["google", "bing", "duckduckgo", "yahoo"].includes(label) ? "search" : "other";
}

function referrerSource(): FunnelSource {
  if (!document.referrer) return "direct";
  try {
    const url = new URL(document.referrer);
    if (url.origin === window.location.origin) return "direct";
    if (/^(?:www\.)?(?:google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com)$/.test(url.hostname)) return "search";
  } catch {
    return "direct";
  }
  return "other";
}

export function funnelSource(): FunnelSource | undefined {
  if (typeof window === "undefined" || !trackingAllowed()) return undefined;
  const campaign = landingSource(new URLSearchParams(window.location.search));
  if (campaign) return campaign;
  try {
    const stored = window.sessionStorage.getItem(SESSION_SOURCE);
    if (stored && (isCampaignSource(stored) ||
      stored === "referral" || stored === "search" || stored === "direct" || stored === "other")) return stored;
  } catch {
    // Some browsers block storage; the action can still be counted.
  }
  return referrerSource();
}

export function countFunnel(event: FunnelEvent, source: FunnelSource | CollectionSlug | undefined = funnelSource()) {
  if (!source || !trackingAllowed()) return;
  // A string uses the CORS-safelisted text/plain type and avoids preflights.
  void fetch(`${API_URL}/funnel`, {
    method: "POST",
    keepalive: true,
    credentials: "omit",
    referrerPolicy: "no-referrer",
    body: JSON.stringify({ event, source }),
  }).catch(() => {});
}

export function countFunnelVisit(params: URLSearchParams) {
  if (!trackingAllowed()) return;
  const campaign = landingSource(params);
  const source = campaign ?? funnelSource();
  if (!source) return;
  try {
    window.sessionStorage.setItem(SESSION_SOURCE, source);
  } catch {
    // The campaign is still usable for this page.
  }
  if (campaign) countFunnel("landing", campaign);

  // Serialize the shared day update across tabs. Browsers without Web Locks
  // skip this counter because localStorage cannot make the update atomic.
  void navigator.locks?.request(LAST_VISIT_DAY, () => {
    if (!trackingAllowed()) return;
    const today = new Date().toISOString().slice(0, 10);
    const stored = window.localStorage.getItem(LAST_VISIT_DAY);
    const previous = stored && /^\d{4}-\d{2}-\d{2}$/.test(stored) ? stored : null;
    if (previous && previous >= today) return;
    window.localStorage.setItem(LAST_VISIT_DAY, today);
    if (previous) countFunnel("return_visit", source);
  }).catch(() => {
    // Without shared storage, there is no evidence of a return visit.
  });
}

// Supabase exposes timestamps for the account's creation/confirmation and sign-in.
export function countFirstSignIn(user: { created_at: string; confirmed_at?: string; last_sign_in_at?: string }) {
  const signedIn = Date.parse(user.last_sign_in_at ?? "");
  if ([user.created_at, user.confirmed_at].some(value =>
    value && Math.abs(signedIn - Date.parse(value)) <= 5_000,
  )) countFunnel("signup");
}
