import {
  createClient as createSupabaseClient,
  type SupabaseClient,
} from "@supabase/supabase-js";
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
  // PKCE ensures only a short-lived, single-use code appears in the URL.
  // supabase-js exchanges it client-side, so no server callback route is needed.
  // This prevents the access token being visible in the address bar, as a real
  // user reported.
  browserClient = createSupabaseClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      auth: {
        flowType: "pkce",
        detectSessionInUrl: true,
        persistSession: true,
        autoRefreshToken: true,
      },
    },
  );
  if (typeof window !== "undefined") {
    let userId: string | undefined;
    browserClient.auth.onAuthStateChange((event, session) => {
      if (event === "INITIAL_SESSION") clearLegacyPendingApply();
      if (event === "SIGNED_OUT" && userId) clearPendingAppliesForUser(userId);
      userId = session?.user.id;
    });
    registerBrowserAuthClient(browserClient);
  }
  return browserClient;
}
