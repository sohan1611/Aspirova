"use client";

import { useSyncExternalStore } from "react";
import { getCountry } from "@/lib/countries";
import { useStoredCountryCode } from "@/lib/country";
import { SERVER_DEFAULT_COUNTRY } from "@/lib/feedOrder";
import { useHydrated } from "@/lib/useHydrated";

export const FEED_ORDER_STORAGE_KEY = "aspirova.feedOrder";
const FEED_ORDER_EVENT = "aspirova:feed-order-change";

function readGlobalFeedOrder(): boolean {
  try {
    return window.localStorage.getItem(FEED_ORDER_STORAGE_KEY) === "global";
  } catch {
    return false;
  }
}

function subscribeFeedOrder(onChange: () => void): () => void {
  window.addEventListener(FEED_ORDER_EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(FEED_ORDER_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function setGlobalFeedOrder(global: boolean): void {
  try {
    if (global) window.localStorage.setItem(FEED_ORDER_STORAGE_KEY, "global");
    else window.localStorage.removeItem(FEED_ORDER_STORAGE_KEY);
  } catch {
    // Storage can be unavailable in privacy-restricted browser contexts.
  }
  window.dispatchEvent(new Event(FEED_ORDER_EVENT));
}

function browserFeedCountry(storedCountry: string | null): string | null {
  const country = getCountry(storedCountry);
  if (country) return country.code;
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return zone === "Asia/Kolkata" || zone === "Asia/Calcutta" ? SERVER_DEFAULT_COUNTRY : null;
  } catch {
    return null;
  }
}

export function useFeedPreference() {
  const storedCountry = useStoredCountryCode();
  const hydrated = useHydrated();
  const global = useSyncExternalStore(subscribeFeedOrder, readGlobalFeedOrder, () => false);
  const countryCode = hydrated ? browserFeedCountry(storedCountry) : SERVER_DEFAULT_COUNTRY;
  return { countryCode, preferredCountry: hydrated && global ? null : countryCode, hydrated };
}
