"use client";

import dynamic from "next/dynamic";
import { useSession } from "@/lib/useSession";

const SignedInNotificationBell = dynamic(() => import("./SignedInNotificationBell"), {
  loading: () => <span aria-hidden="true" className="size-9" />,
});

export default function NotificationBell() {
  const session = useSession();
  if (!session) return null;

  return <SignedInNotificationBell key={session.user.id} userId={session.user.id} accessToken={session.access_token} />;
}
