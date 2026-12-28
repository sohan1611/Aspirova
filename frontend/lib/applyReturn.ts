const RETURN_PARAM = "apply_return";
const LOCAL_ORIGIN = "https://www.aspirova.org";
const MAX_RETURN_LENGTH = 2048;

// Keep the original query spelling and order. Inspect decoded forms without
// ever using one of them as the navigation target.
export function safeApplyReturn(value: string | null): string | null {
  if (!value || value.length > MAX_RETURN_LENGTH || value.includes("#")) return null;
  let decoded = value;
  for (let pass = 0; pass < 5; pass++) {
    const path = decoded.split("?")[0];
    if (!path.startsWith("/") || path.startsWith("//") || path.includes("\\") ||
        [...decoded].some(char => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)) return null;
    const url = new URL(path, LOCAL_ORIGIN);
    if (url.origin !== LOCAL_ORIGIN || !/^\/opportunity\/[^/]+\/?$/.test(url.pathname)) return null;
    let next: string;
    try {
      next = decodeURIComponent(decoded);
    } catch {
      return pass > 0 ? value : null;
    }
    if (next === decoded) return value;
    decoded = next;
  }
  return null;
}

export function applyAuthRedirect(href: string, recovery: boolean): string | undefined {
  const url = new URL(href);
  const target = safeApplyReturn(`${url.pathname}${url.search}`);
  if (!target) return undefined;
  const callback = new URL(recovery ? "/reset-password" : url.pathname, url.origin);
  callback.searchParams.set(RETURN_PARAM, target);
  return callback.href;
}

export function readAuthCallback(href: string) {
  const url = new URL(href);
  const hash = new URLSearchParams(url.hash.slice(1));
  const rejected = ["error", "error_code", "error_description"].some(
    key => url.searchParams.has(key) || hash.has(key),
  );
  const code = url.searchParams.has("code");
  const implicit = hash.has("access_token");
  const recovery = url.pathname === "/reset-password";
  const target = safeApplyReturn(url.searchParams.get(RETURN_PARAM));
  return {
    recovery, rejected, code, implicit,
    // The reset email carries its own one-time token, so the link works in a
    // browser that never asked for the reset. A fragment never reaches a server.
    tokenHash: recovery ? hash.get("token_hash") : null,
    target: target && (recovery || new URL(target, LOCAL_ORIGIN).pathname === url.pathname) ? target : null,
  };
}

export function didAuthCallbackSucceed(
  initial: ReturnType<typeof readAuthCallback>,
  current: ReturnType<typeof readAuthCallback>,
): boolean {
  // Supabase removes the callback credential after its exchange succeeds.
  return !initial.rejected && ((initial.code && !current.code) || (initial.implicit && !current.implicit));
}

let initialCallback: ReturnType<typeof readAuthCallback> | undefined;

export function captureAuthCallback() {
  if (!initialCallback && window.location?.href) {
    const callback = readAuthCallback(window.location.href);
    if (callback.code || callback.implicit || callback.rejected || callback.recovery || callback.target) {
      initialCallback = callback;
    }
  }
  return initialCallback;
}

const RECOVERY_KEY = "aspirova:password-recovery";

// A verified reset must survive a reload or a discarded mobile tab. Only the
// account and return path are kept, for this tab, until the password changes.
export function rememberRecovery(userId: string, target: string | null) {
  try {
    window.sessionStorage.setItem(RECOVERY_KEY, JSON.stringify({ userId, target }));
  } catch {
    // Without storage, a reload asks for a new link.
  }
}

export function recallRecovery(userId: string): { target: string | null } | null {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(RECOVERY_KEY) ?? "null");
    if (saved?.userId !== userId) return null;
    return { target: safeApplyReturn(typeof saved.target === "string" ? saved.target : null) };
  } catch {
    return null;
  }
}

export function forgetRecovery() {
  try {
    window.sessionStorage.removeItem(RECOVERY_KEY);
  } catch {
    // Nothing was stored.
  }
}

let continuation: { target: string; userId: string } | null = null;

export function prepareApplyContinuation(target: string, userId: string) {
  continuation = { target, userId };
}

export function takeApplyContinuation(target: string, userId: string): boolean {
  if (!continuation || continuation.target !== target) return false;
  const matches = continuation.userId === userId;
  continuation = null;
  return matches;
}

export function clearApplyContinuationForAccount(userId?: string) {
  if (continuation?.userId !== userId) continuation = null;
}
