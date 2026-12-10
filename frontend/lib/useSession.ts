"use client";

import { useEffect, useSyncExternalStore } from "react";
import type { Session } from "@supabase/supabase-js";
import { clearAuthPending } from "./authPending";
import { clearLegacyPendingApply } from "./pendingApply";
import { whenBrowserAuthClientReady } from "./supabase/browserAuthClient";

const AUTH_HASH_PARAMS = [
  "access_token",
  "refresh_token",
  "provider_token",
  "provider_refresh_token",
  "expires_in",
  "expires_at",
  "token_type",
  "type",
];

function getUrlWithoutAuthArtifacts(href: string): string | null {
  const url = new URL(href);
  let changed = false;

  if (url.searchParams.has("code")) {
    url.searchParams.delete("code");
    changed = true;
  }

  const hashParams = new URLSearchParams(url.hash.slice(1));
  for (const param of AUTH_HASH_PARAMS) {
    if (hashParams.has(param)) {
      hashParams.delete(param);
      changed = true;
    }
  }

  if (!changed) return null;

  url.hash = hashParams.toString();
  return `${url.pathname}${url.search}${url.hash}`;
}

function scrubAuthArtifactsFromUrl() {
  if (typeof window === "undefined") return;

  const cleanUrl = getUrlWithoutAuthArtifacts(window.location.href);
  if (cleanUrl) {
    window.history.replaceState(window.history.state, "", cleanUrl);
  }
}

export type SessionState = {
  session: Session | null;
  /**
   * True once the initial lookup has settled. A caller that must tell "no
   * session" apart from "not looked yet" — the password reset page, which
   * otherwise flashes an expired-link message while the code is exchanged —
   * needs this; `useSession` alone reports both as null.
   */
  resolved: boolean;
};

const INITIAL_SESSION: SessionState = { session: null, resolved: false };
const authStorageKey = /^sb-.+-auth-token$/;
const listeners = new Set<() => void>();
let state = INITIAL_SESSION;
let watching = false;
let loadingClient = false;

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function publish(session: Session | null, resolved: boolean) {
  state = { session, resolved };
  if (resolved && !session) clearAuthPending();
  for (const listener of listeners) listener();
}

function needsAuthClient() {
  if (getUrlWithoutAuthArtifacts(window.location.href) !== null) return true;
  try {
    for (let index = 0; index < window.localStorage.length; index++) {
      if (authStorageKey.test(window.localStorage.key(index) ?? "")) return true;
    }
    return false;
  } catch {
    // Let Supabase handle browsers where reading local storage is blocked.
    return true;
  }
}

function loadAuthClient() {
  if (loadingClient) return;
  loadingClient = true;
  void import("./supabase/client")
    .then(({ createClient }) => createClient())
    .catch(() => {
      loadingClient = false;
      publish(null, true);
    });
}

function watchSession() {
  if (watching) return;
  watching = true;

  // A signed-out tab still picks up a sign-in in another tab before it has
  // loaded Supabase's own cross-tab listener.
  function onStorage(event: StorageEvent) {
    if (event.key && authStorageKey.test(event.key) && event.newValue) loadAuthClient();
  }
  window.addEventListener("storage", onStorage);
  whenBrowserAuthClientReady((supabase) => {
    loadingClient = true;
    window.removeEventListener("storage", onStorage);
    supabase.auth.getSession().then(({ data }) => {
      publish(data.session, true);
      // Supabase needs the PKCE code until the initial exchange settles.
      scrubAuthArtifactsFromUrl();
    }).catch(() => publish(null, true));
    supabase.auth.onAuthStateChange((_event, session) => publish(session, state.resolved));
  });

  if (needsAuthClient()) loadAuthClient();
  else if (!loadingClient) {
    clearLegacyPendingApply();
    publish(null, true);
  }
}

export function useSessionState(): SessionState {
  const snapshot = useSyncExternalStore(subscribe, () => state, () => INITIAL_SESSION);
  useEffect(watchSession, []);
  return snapshot;
}

export function useSession(): Session | null {
  return useSessionState().session;
}
