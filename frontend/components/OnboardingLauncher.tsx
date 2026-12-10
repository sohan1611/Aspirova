"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";
import { OPEN_ONBOARDING_EVENT } from "@/lib/onboarding";
import { useSession } from "@/lib/useSession";

const OnboardingDialog = dynamic(() => import("./OnboardingDialog"), { ssr: false });

export default function OnboardingLauncher() {
  const session = useSession();
  const accessToken = session?.access_token;
  const userId = session?.user.id;
  const syncedUserRef = useRef<string | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const show = () => setOpen(true);
    window.addEventListener(OPEN_ONBOARDING_EVENT, show);
    return () => window.removeEventListener(OPEN_ONBOARDING_EVENT, show);
  }, []);

  useEffect(() => {
    if (!accessToken || !userId) {
      syncedUserRef.current = null;
      return;
    }
    if (syncedUserRef.current === userId) return;
    let cancelled = false;
    void import("@/lib/country")
      .then(({ syncAccountPreferences }) => {
        if (!cancelled) return syncAccountPreferences(accessToken, () => !cancelled);
      })
      .then(() => {
        if (!cancelled) syncedUserRef.current = userId;
      })
      .catch(() => {
        // Background sync: stay quiet and try again on the next page load.
      });
    return () => { cancelled = true; };
  }, [accessToken, userId]);

  return open ? <OnboardingDialog onClose={() => setOpen(false)} /> : null;
}
