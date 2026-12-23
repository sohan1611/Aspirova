import type { SupabaseClient } from "@supabase/supabase-js";

type CallbackAccount = Promise<string | null>;
type ReadyListener = (client: SupabaseClient, callbackAccount?: CallbackAccount) => void;

let browserAuthClient: SupabaseClient | undefined;
let initialCallbackAccount: CallbackAccount | undefined;
const listeners = new Set<ReadyListener>();

export function registerBrowserAuthClient(client: SupabaseClient, callbackAccount?: CallbackAccount) {
  browserAuthClient = client;
  initialCallbackAccount = callbackAccount;
  for (const listener of listeners) listener(client, callbackAccount);
  listeners.clear();
}

export function whenBrowserAuthClientReady(listener: ReadyListener) {
  if (browserAuthClient) listener(browserAuthClient, initialCallbackAccount);
  else listeners.add(listener);
}
