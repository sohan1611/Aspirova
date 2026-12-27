"use client";

import { useSyncExternalStore } from "react";
import { eligibilitySnapshot, subscribeEligibility } from "./eligibilityAccountStore";
import { useSessionState } from "./useSession";

export function useEligibilityAccount() {
  const { session, resolved } = useSessionState();
  const accessToken = session?.access_token;
  const account = useSyncExternalStore(
    subscribeEligibility,
    () => eligibilitySnapshot(accessToken),
    () => null,
  );
  return { account, session, resolved, accessToken };
}
