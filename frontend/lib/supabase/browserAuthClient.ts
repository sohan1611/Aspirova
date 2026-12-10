import type { SupabaseClient } from "@supabase/supabase-js";

let browserAuthClient: SupabaseClient | undefined;
const listeners = new Set<(client: SupabaseClient) => void>();

export function registerBrowserAuthClient(client: SupabaseClient) {
  browserAuthClient = client;
  for (const listener of listeners) listener(client);
  listeners.clear();
}

export function whenBrowserAuthClientReady(listener: (client: SupabaseClient) => void) {
  if (browserAuthClient) listener(browserAuthClient);
  else listeners.add(listener);
}
