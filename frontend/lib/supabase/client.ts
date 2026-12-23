import {
  createClient as createSupabaseClient,
  type SupabaseClient,
} from "@supabase/supabase-js";
import { captureAuthCallback } from "../applyReturn";
import { clearLegacyPendingApply, clearPendingAppliesForUser } from "../pendingApply";
import { registerBrowserAuthClient } from "./browserAuthClient";

// Auth state lives entirely client-side in Phase 1 (Doc 07 Part 1.7: "basic
// auth UI"). No server-side session/middleware yet - lib/authPending.ts
// handles the SSR auth flash before the client session resolves.
// Revisit if a server-rendered "your bookmarks" page is added.
let browserClient: SupabaseClient | undefined;

export function createClient(): SupabaseClient {
  // Singleton: one browser client per tab. Multiple GoTrueClient instances
  // share the same localStorage auth key and fight over token auto-refresh +
  // storage events, which storms into runaway CPU/memory on pages that mount
  // several useSession() consumers at once (e.g. /pricing). @supabase/ssr's
  // createBrowserClient memoised for us; raw createClient does not, so we do.
  if (browserClient) return browserClient;
  const callback = typeof window === "undefined" ? undefined : captureAuthCallback();
  const code = callback?.code && !callback.rejected && (callback.target || callback.recovery)
    ? new URL(window.location.href).searchParams.get("code")
    : null;
  // Apply and recovery need the account from this exchange. A session read
  // alone can return an existing account or one that signed in in another tab.
  // Other sign-in surfaces use the SDK's automatic PKCE callback.
  browserClient = createSupabaseClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      auth: {
        flowType: "pkce",
        detectSessionInUrl: !code,
        persistSession: true,
        autoRefreshToken: true,
      },
    },
  );
  if (typeof window !== "undefined") {
    let userId: string | undefined;
    let recoveryUserId: string | undefined;
    browserClient.auth.onAuthStateChange((event, session) => {
      if (event === "PASSWORD_RECOVERY") recoveryUserId = session?.user.id;
      if (event === "INITIAL_SESSION") clearLegacyPendingApply();
      if (event === "SIGNED_OUT" && userId) clearPendingAppliesForUser(userId);
      userId = session?.user.id;
    });
    const callbackAccount = code
      ? browserClient.auth.exchangeCodeForSession(code).then(({ data, error }) => {
        const exchangedId = data.session?.user.id;
        if (error || (callback?.recovery && recoveryUserId !== exchangedId)) return null;
        return exchangedId ?? null;
      }).catch(() => null)
      : undefined;
    registerBrowserAuthClient(browserClient, callbackAccount);
  }
  return browserClient;
}
