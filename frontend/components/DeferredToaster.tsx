"use client";

import dynamic from "next/dynamic";
import { useSyncExternalStore } from "react";
import { hasToastRequest, subscribeToToastRequests } from "@/lib/toast";

const Toaster = dynamic(() => import("@/components/ui/sonner").then(module => module.Toaster), { ssr: false });
const noToastRequest = () => false;

export default function DeferredToaster() {
  const requested = useSyncExternalStore(subscribeToToastRequests, hasToastRequest, noToastRequest);
  return requested ? <Toaster /> : null;
}
