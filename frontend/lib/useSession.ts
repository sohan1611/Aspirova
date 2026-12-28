"use client";

import { useEffect, useSyncExternalStore } from "react";
import type { Session } from "@supabase/supabase-js";
import { setEligibilitySession } from "./eligibilityAccountStore";
import { countFirstSignIn } from "./funnel";
import { clearAuthPending } from "./authPending";
import { captureAuthCallback, clearApplyContinuationForAccount, didAuthCallbackSucceed, forgetRecovery, prepareApplyContinuation, readAuthCallback, recallRecovery, rememberRecovery } from "./applyReturn";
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
  "error",
  "error_code",
  "error_description",
  "sb",
];

function getUrlWithoutAuthArtifacts(href: string): string | null {
  const url = new URL(href);
  let changed = false;

  for (const param of ["code", "error", "error_code", "error_description"]) {
    if (url.searchParams.has(param)) {
      url.searchParams.delete(param);
      changed = true;
    }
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
  recovery?: { verified: boolean; target: string | null; userId?: string; tokenHash?: string | null };
  applyReturnFailed?: boolean;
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

function publish(session: Session | null, resolved: boolean, callbackState: Partial<Pick<SessionState, "recovery" | "applyReturnFailed">> = {}) {
  clearApplyContinuationForAccount(session?.user.id);
  state = { ...state, session, resolved, ...callbackState };
  setEligibilitySession(session?.access_token, session?.user.id);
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

function loadAuthClient(onFailure = () => publish(null, true)) {
  if (loadingClient) return;
  loadingClient = true;
  void import("./supabase/client")
    .then(({ createClient }) => createClient())
    .catch(() => {
      loadingClient = false;
      onFailure();
    });
}

function watchSession() {
  if (watching) return;
  watching = true;
  const callback = captureAuthCallback();

  function settle(session: Session | null, exchangedUserId?: string | null) {
    const verified = !!(session && callback && (exchangedUserId === undefined
      ? !callback.target && !callback.recovery &&
        didAuthCallbackSucceed(callback, readAuthCallback(window.location.href))
      : session.user.id === exchangedUserId));
    if (callback?.recovery) {
      scrubAuthArtifactsFromUrl();
      // A new or failed link never inherits an earlier verification.
      const tokenHash = callback.rejected ? null : callback.tokenHash;
      const saved = session && !callback.code && !callback.implicit && !callback.rejected && !tokenHash
        ? recallRecovery(session.user.id) : null;
      const target = callback.target ?? saved?.target ?? null;
      if (verified && session) rememberRecovery(session.user.id, target);
      else if (!saved) forgetRecovery();
      publish(session, true, { recovery: { verified: verified || !!saved, target, userId: session?.user.id, tokenHash } });
    } else if (callback?.target) {
      window.history.replaceState(window.history.state, "", callback.target);
      if (verified && session) {
        countFirstSignIn(session.user);
        prepareApplyContinuation(callback.target, session.user.id);
      }
      publish(session, true, { applyReturnFailed: !verified });
    } else {
      scrubAuthArtifactsFromUrl();
      if (verified && session) countFirstSignIn(session.user);
      publish(session, true);
    }
  }

  // A signed-out tab still picks up a sign-in in another tab before it has
  // loaded Supabase's own cross-tab listener.
  function onStorage(event: StorageEvent) {
    if (event.key && authStorageKey.test(event.key) && event.newValue) loadAuthClient();
  }
  window.addEventListener("storage", onStorage);
  whenBrowserAuthClientReady((supabase, callbackAccount) => {
    loadingClient = true;
    window.removeEventListener("storage", onStorage);
    void Promise.resolve(callbackAccount).then(async exchangedUserId => {
      const { data } = await supabase.auth.getSession();
      settle(data.session, exchangedUserId);
    }).catch(() => settle(null));
    supabase.auth.onAuthStateChange((_event, session) => publish(session, state.resolved));
  });

  if (needsAuthClient()) loadAuthClient(() => settle(null));
  else if (!loadingClient) {
    clearLegacyPendingApply();
    settle(null);
  }
}

/** Record the answer for an emailed reset token: the session it opened, or null if it was refused. */
export function settleRecoveryToken(session: Session | null) {
  const target = state.recovery?.target ?? null;
  // The token is spent or dead. A reload should use the saved verification.
  const url = new URL(window.location.href);
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}`);
  if (session) rememberRecovery(session.user.id, target);
  const current = session ?? state.session;
  publish(current, true, { recovery: { verified: !!session, target, userId: current?.user.id } });
}

export function useSessionState(): SessionState {
  const snapshot = useSyncExternalStore(subscribe, () => state, () => INITIAL_SESSION);
  useEffect(watchSession, []);
  return snapshot;
}

export function useSession(): Session | null {
  return useSessionState().session;
}
